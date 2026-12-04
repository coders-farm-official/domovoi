"""A tiny ZIM archive for the Kiwix plugin's functional cards.

Writes ``tiny.zim`` (a few KB) next to this file: three short articles
(the main page, "Red panda", "Sourdough"), the metadata a Kiwix library
lists (Name, Title, Language, Creator, Publisher, Date, Description), and
the ``W/mainPage`` redirect. Pure stdlib, written from the published
format (https://wiki.openzim.org/wiki/ZIM_file_format): version 6.1 (the
new namespace scheme), one uncompressed cluster, the MD5 checksum at the
end. No full-text (Xapian) index: a search falls back to title
suggestions, which libzim builds from the title pointer list.

Licence: the code and the article text are written for this repository
and are MIT like the rest of it. No libzim / python-libzim (GPL) involved.

    python tiny_zim.py          # (re)writes tiny.zim; the bytes are reproducible
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

MAGIC = 72173914
MAJOR, MINOR = 6, 1
NO_PAGE = 0xFFFFFFFF
REDIRECT = 0xFFFF
OUT = Path(__file__).resolve().parent / "tiny.zim"


def _page(title: str, body: str) -> bytes:
    return (f"<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>{title}</title></head>"
            f"<body><h1>{title}</h1>{body}</body></html>").encode("utf-8")


ARTICLES = [
    ("index", "Tiny Domovoi test library", _page(
        "Tiny Domovoi test library",
        "<p>A three-page test archive for the Domovoi Kiwix plugin.</p>"
        "<ul><li><a href=\"Red_panda\">Red panda</a></li>"
        "<li><a href=\"Sourdough\">Sourdough</a></li></ul>")),
    ("Red_panda", "Red panda", _page(
        "Red panda",
        "<p>The red panda is a small mammal of the eastern Himalayas and south-western "
        "China. It has reddish-brown fur, a long ringed tail and lives mostly in trees, "
        "where it eats bamboo leaves, fruit and eggs.</p>")),
    ("Sourdough", "Sourdough", _page(
        "Sourdough",
        "<p>Sourdough is bread leavened by a starter: flour and water fermented by wild "
        "yeast and lactic acid bacteria. The bacteria give the loaf its sour taste.</p>")),
]

METADATA = {
    "Name": "domovoi_test_tiny",
    "Title": "Tiny Domovoi test library",
    "Language": "eng",
    "Creator": "Domovoi functional tests",
    "Publisher": "Domovoi functional tests",
    "Date": "2026-12-04",
    "Description": "Three short articles for testing the Kiwix plugin",
    "Counter": "text/html=3",
}


def build() -> bytes:
    """The archive's bytes (deterministic)."""
    mimes = ["text/html", "text/plain"]
    # (namespace, path, title, mime index or None for a redirect, blob bytes or target path)
    entries: list[tuple[str, str, str, int | None, object]] = []
    for path, title, html in ARTICLES:
        entries.append(("C", path, title, 0, html))
    for key, value in METADATA.items():
        entries.append(("M", key, "", 1, value.encode("utf-8")))
    entries.append(("W", "mainPage", "", None, ("C", "index")))
    entries.sort(key=lambda e: (e[0].encode(), e[1].encode("utf-8")))
    index_of = {(e[0], e[1]): i for i, e in enumerate(entries)}

    blobs: list[bytes] = []
    blob_of: dict[int, int] = {}
    for i, e in enumerate(entries):
        if e[3] is not None:
            blob_of[i] = len(blobs)
            blobs.append(e[4])  # type: ignore[arg-type]

    def dirent(i: int) -> bytes:
        ns, path, title, mime, payload = entries[i]
        tail = path.encode("utf-8") + b"\0" + title.encode("utf-8") + b"\0"
        if mime is None:
            target = index_of[payload]  # type: ignore[index]
            return struct.pack("<HBcII", REDIRECT, 0, ns.encode(), 0, target) + tail
        return struct.pack("<HBcIII", mime, 0, ns.encode(), 0, 0, blob_of[i]) + tail

    dirents = [dirent(i) for i in range(len(entries))]
    n = len(entries)

    mime_list = b"".join(m.encode() + b"\0" for m in mimes) + b"\0"
    mime_pos = 80
    path_ptr_pos = mime_pos + len(mime_list)
    title_ptr_pos = path_ptr_pos + 8 * n
    dirent_pos = title_ptr_pos + 4 * n
    offsets, pos = [], dirent_pos
    for d in dirents:
        offsets.append(pos)
        pos += len(d)
    cluster_ptr_pos = pos
    cluster_pos = cluster_ptr_pos + 8

    # One cluster, compression 1 (none), 4-byte offsets: n+1 offsets, then blobs.
    table, at = [], 4 * (len(blobs) + 1)
    for b in blobs:
        table.append(at)
        at += len(b)
    table.append(at)
    cluster = b"\x01" + struct.pack(f"<{len(table)}I", *table) + b"".join(blobs)
    checksum_pos = cluster_pos + len(cluster)

    def title_key(i: int) -> tuple[bytes, bytes]:
        ns, path, title, _, _ = entries[i]
        return ns.encode(), (title or path).encode("utf-8")

    title_order = sorted(range(n), key=title_key)
    uuid = hashlib.md5(b"domovoi tiny test zim").digest()
    header = struct.pack("<IHH16sIIQQQQIIQ", MAGIC, MAJOR, MINOR, uuid, n, 1, path_ptr_pos,
                         title_ptr_pos, cluster_ptr_pos, mime_pos, index_of[("W", "mainPage")],
                         NO_PAGE, checksum_pos)
    assert len(header) == 80
    body = (header + mime_list + struct.pack(f"<{n}Q", *offsets)
            + struct.pack(f"<{n}I", *title_order) + b"".join(dirents)
            + struct.pack("<Q", cluster_pos) + cluster)
    assert len(body) == checksum_pos
    return body + hashlib.md5(body).digest()


if __name__ == "__main__":
    data = build()
    OUT.write_bytes(data)
    print(f"wrote {OUT} ({len(data)} bytes)")
