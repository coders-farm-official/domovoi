"""The functional suite's tiny ZIM fixture (tests/functional/fixtures/tiny.zim).

Reads the archive back with an independent minimal reader written from the
format description: header, MIME list, path and title pointer lists,
dirents, the cluster and the MD5 checksum. Files only.
"""

from __future__ import annotations

import hashlib
import importlib.util
import struct
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "functional" / "fixtures"


def _builder():
    spec = importlib.util.spec_from_file_location("tiny_zim_probe", FIXTURES / "tiny_zim.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _cstr(data: bytes, at: int) -> tuple[str, int]:
    end = data.index(b"\0", at)
    return data[at:end].decode("utf-8"), end + 1


def _read(data: bytes) -> dict:
    (magic, major, minor, _uuid, n, clusters, path_ptr, title_ptr, cluster_ptr, mime_pos,
     main, layout, checksum_pos) = struct.unpack_from("<IHH16sIIQQQQIIQ", data, 0)
    assert magic == 72173914 and (major, minor) == (6, 1)
    assert layout == 0xFFFFFFFF and clusters == 1
    assert checksum_pos == len(data) - 16
    assert hashlib.md5(data[:checksum_pos]).digest() == data[checksum_pos:]
    mimes, at = [], mime_pos
    while True:
        m, at = _cstr(data, at)
        if not m:
            break
        mimes.append(m)
    (cluster_at,) = struct.unpack_from("<Q", data, cluster_ptr)
    assert data[cluster_at] & 0x0F in (0, 1)              # uncompressed
    first = struct.unpack_from("<I", data, cluster_at + 1)[0]
    offs = struct.unpack_from(f"<{first // 4}I", data, cluster_at + 1)
    blobs = [data[cluster_at + 1 + a: cluster_at + 1 + b] for a, b in zip(offs, offs[1:])]
    entries = []
    for i in range(n):
        (off,) = struct.unpack_from("<Q", data, path_ptr + 8 * i)
        mime, _plen, ns = struct.unpack_from("<HBc", data, off)
        if mime == 0xFFFF:
            target = struct.unpack_from("<I", data, off + 8)[0]
            path, at = _cstr(data, off + 12)
            entries.append({"ns": ns.decode(), "path": path, "redirect": target})
        else:
            _cl, blob = struct.unpack_from("<II", data, off + 8)
            path, at = _cstr(data, off + 16)
            title, _ = _cstr(data, at)
            entries.append({"ns": ns.decode(), "path": path, "title": title or path,
                            "mime": mimes[mime], "blob": blobs[blob]})
    keys = [(e["ns"], e["path"].encode()) for e in entries]
    assert keys == sorted(keys), "path pointer list must be sorted"
    order = struct.unpack_from(f"<{n}I", data, title_ptr)
    titles = [(entries[i]["ns"], entries[i].get("title", entries[i]["path"]).encode()) for i in order]
    assert titles == sorted(titles), "title pointer list must be sorted"
    return {"entries": entries, "main": main}


def test_the_fixture_is_the_builders_output() -> None:
    assert (FIXTURES / "tiny.zim").read_bytes() == _builder().build()


def test_the_archive_reads_back() -> None:
    data = (FIXTURES / "tiny.zim").read_bytes()
    assert len(data) < 8192
    z = _read(data)
    by = {(e["ns"], e["path"]): e for e in z["entries"]}
    main = z["entries"][z["main"]]
    assert (main["ns"], main["path"]) == ("W", "mainPage")
    index = z["entries"][main["redirect"]]
    assert (index["ns"], index["path"]) == ("C", "index")
    assert b"Red panda" in index["blob"]
    assert by[("C", "Red_panda")]["mime"] == "text/html"
    assert b"bamboo" in by[("C", "Red_panda")]["blob"]
    assert by[("C", "Sourdough")]["title"] == "Sourdough"
    for key in ("Name", "Title", "Language", "Creator", "Publisher", "Date", "Description"):
        assert by[("M", key)]["mime"] == "text/plain" and by[("M", key)]["blob"]
