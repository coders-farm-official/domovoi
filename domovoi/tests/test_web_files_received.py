"""Files and a file received from a friend house (1.6.0, P3; FRIEND-SHARES
1.7, 2.2, 2.4; security F1, F2, F7), through the dashboard's own routes.

Pinned:

* F1, the mark goes with the file: a move (or a rename) follows it, a
  delete drops it, "Compress to .zip" of a marked file or of a folder that
  holds one marks the zip (the worst flag), an import copies the mark, an
  extract of a marked zip marks every file it makes; a browse entry says
  ``from_friend`` and the flag; "Make my own copy" makes an unmarked copy
  for a linked person only.
* F2, the house's own readers stay away from a marked file, wherever it
  is: no thumbnail is made (the maker never runs), the Documents editor's
  parsers answer 409 ``received_item``, a print naming it is refused. A
  copy made one's own is read like any other file.
* F7, nothing a friend sent renders on the dashboard's origin: a received
  .html, .svg and .xml come back from every route that can return a
  received file's bytes (Files' download, Documents' raw, Images' raw) as
  an attachment with nosniff and the sandbox CSP, never inline.
"""

from __future__ import annotations

import asyncio
import io
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import web.backend.api.files as files_api
import web.backend.api.images as images_api
from domovoi.db.session import session_scope
from domovoi.friend_houses import received_files as rf
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_images_api import worker  # noqa: F401  (the thumbnail worker, run by hand)
from web.backend.api import files_security, media_thumbs
from web.backend.api.files_security import MediaLibrary
from web.backend.main import app

pytestmark = requires_db

DEV = "browser-test"


def _lib(lid: str, root, **kw) -> MediaLibrary:
    base = dict(id=lid, label=lid, kind="core", icon="folder", kind_icon="folder", owner=None, root_path=root,
                editable=True, importable=True, doc_editing=lid == "core:documents", reindex_kind=None,
                present=True,
                # The real registry's view (files_security.build_core_libraries).
                view="documents" if lid == "core:documents" else None)
    base.update(kw)
    return MediaLibrary(**base)


@pytest.fixture
def house(tmp_path, monkeypatch):
    from domovoi.config import settings

    roots = {k: tmp_path / k for k in ("docs", "pics", "usb", "thumbs")}
    for d in roots.values():
        d.mkdir()
    libs = [_lib("core:documents", roots["docs"]), _lib("core:pictures", roots["pics"]),
            _lib("removable:E", roots["usb"], kind="removable", editable=False, importable=False)]

    async def build():
        return list(libs)

    for mod in (files_api, images_api, files_security):
        monkeypatch.setattr(mod, "build_libraries", build)
    monkeypatch.setattr(settings, "documents_dir", str(roots["docs"]))
    monkeypatch.setattr(images_api.core_settings, "image_thumbs_dir", str(roots["thumbs"]))
    media_thumbs.KNOWN.clear()
    media_thumbs.forget_registry()
    asyncio.run(_truncate())
    yield roots
    media_thumbs.forget_registry()


async def _truncate() -> None:
    async with session_scope() as s:
        await s.execute(text("TRUNCATE friend_received_files"))


def _mark(lib: str, rel: str, flag: str = "none") -> None:
    async def go():
        async with session_scope() as s:
            await rf.record(s, lib, rel, friend_id=None, house_key=None, friend_name="The Smiths", share_id=None,
                            flag=flag)

    asyncio.run(go())


def _marks() -> dict[tuple[str, str], str]:
    async def go():
        async with session_scope() as s:
            return {(r[0], r[1]): r[2] for r in await s.execute(text(
                "SELECT library_id, rel_path, flag FROM friend_received_files"))}

    return asyncio.run(go())


def _client():
    return TestClient(app, headers={"X-Requested-With": "domovoi-tests"})


# ─── F1: the mark goes with the file ──────────────────────────────────────


def test_a_move_or_rename_keeps_the_mark_and_a_delete_drops_it(house) -> None:
    docs = house["docs"]
    (docs / "From The Smiths").mkdir()
    (docs / "From The Smiths" / "tool.exe").write_bytes(b"MZ")
    (docs / "kept").mkdir()
    _mark("core:documents", "From The Smiths/tool.exe", "program")
    with _client() as c:
        browse = c.get("/api/files/browse", params={"library_id": "core:other", "path": "From The Smiths"})
        entry = browse.json()["entries"][0]
        assert (entry["from_friend"], entry["flag"]) == ("The Smiths", "program")
        assert entry["flag_text"] == "Program: only open it if you expected it"
        r = c.post("/api/files/move", json={"source_library_id": "core:documents", "paths": ["From The Smiths"],
                                             "target_library_id": "core:documents", "target_path": "kept",
                                             "device_id": DEV})
        assert r.json()["moved"] == ["kept/From The Smiths"]
        assert _marks() == {("core:documents", "kept/From The Smiths/tool.exe"): "program"}
        # Into another library: Pictures.
        r = c.post("/api/files/move", json={"source_library_id": "core:documents",
                                             "paths": ["kept/From The Smiths/tool.exe"],
                                             "target_library_id": "core:pictures", "target_path": "",
                                             "device_id": DEV})
        assert r.json()["moved"] == ["tool.exe"]
        assert _marks() == {("core:pictures", "tool.exe"): "program"}
        plain = c.get("/api/files/browse", params={"library_id": "core:pictures"}).json()["entries"][0]
        assert plain["from_friend"] == "The Smiths"
        r = c.post("/api/files/delete", json={"library_id": "core:pictures", "paths": ["tool.exe"]})
        assert r.json()["deleted"] == ["tool.exe"]
        assert _marks() == {}


def test_a_zip_made_from_a_received_file_is_received_too(house) -> None:
    docs = house["docs"]
    (docs / "mine.txt").write_text("mine")
    (docs / "Box").mkdir()
    (docs / "Box" / "theirs.zip").write_bytes(b"PK")
    (docs / "Box" / "notes.txt").write_text("x")
    _mark("core:documents", "Box/theirs.zip", "locked")
    with _client() as c:
        mine = c.post("/api/files/compress", json={"library_id": "core:documents", "paths": ["mine.txt"],
                                                    "device_id": DEV})
        assert mine.status_code == 200, mine.text
        box = c.post("/api/files/compress", json={"library_id": "core:documents", "paths": ["Box"],
                                                   "device_id": DEV})
        assert box.status_code == 200, box.text
    marks = _marks()
    assert ("core:documents", "mine.zip") not in marks
    assert marks[("core:documents", "Box.zip")] == "locked"


def test_an_extract_of_a_received_zip_marks_every_file_it_makes(house) -> None:
    docs = house["docs"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("pack/a.txt", "a")
        z.writestr("pack/b/c.txt", "c")
    (docs / "pack.zip").write_bytes(buf.getvalue())
    (docs / "own.zip").write_bytes(buf.getvalue())
    _mark("core:documents", "pack.zip")
    with _client() as c:
        r = c.post("/api/files/extract", json={"library_id": "core:documents", "path": "pack.zip",
                                                "device_id": DEV})
        assert r.status_code == 200, r.text
        theirs = r.json()["saved"]
        r = c.post("/api/files/extract", json={"library_id": "core:documents", "path": "own.zip",
                                                "device_id": DEV})
        ours = r.json()["saved"]
    marks = _marks()
    assert (("core:documents", f"{theirs}/a.txt") in marks and ("core:documents", f"{theirs}/b/c.txt") in marks)
    assert not any(rel.startswith(f"{ours}/") for _l, rel in marks)


def test_an_import_copies_the_mark(house) -> None:
    usb = house["usb"]
    (usb / "Stuff").mkdir()
    (usb / "Stuff" / "theirs.pdf").write_bytes(b"%PDF")
    (usb / "Stuff" / "mine.pdf").write_bytes(b"%PDF")
    _mark("removable:E", "Stuff/theirs.pdf", "none")
    with _client() as c:
        r = c.post("/api/files/import", json={"source_library_id": "removable:E", "source_path": "Stuff",
                                               "target_library_id": "core:documents", "target_path": "",
                                               "device_id": DEV})
        assert r.status_code == 200, r.text
    marks = _marks()
    assert ("core:documents", "Stuff/theirs.pdf") in marks and ("removable:E", "Stuff/theirs.pdf") in marks
    assert ("core:documents", "Stuff/mine.pdf") not in marks


def test_make_my_own_copy_applies_the_files_rules_then_asks_the_core(house, monkeypatch) -> None:
    """The web applies the Files write rules and forwards to the core (which
    decides who is asking and copies: test_friend_shares_files); it loads
    nothing of the share code itself (review of a5dddfa1c, item 7)."""
    sent = []

    async def post(path, body=None, timeout=30.0, headers=None):
        sent.append((path, body))
        return 200, {"library_id": "core:documents", "path": "theirs (2).txt", "name": "theirs (2).txt"}

    monkeypatch.setattr(files_api, "post_admin", post)
    body = {"library_id": "core:other", "path": "theirs.txt", "to_path": "", "device_id": DEV}
    with _client() as c:
        assert c.post("/api/files/make-own-copy", json=body, headers={"X-Requested-With": ""}).status_code == 403
        r = c.post("/api/files/make-own-copy", json=body)
        assert r.status_code == 200, r.text
        refused = c.post("/api/files/make-own-copy", json={**body, "to_library_id": "removable:E"})
        assert refused.status_code == 403          # a read-only drive: refused here, never forwarded
    assert sent == [("/v1/admin/friend-houses/files/make-own-copy",
                     {"library_id": "core:other", "path": "theirs.txt", "to_path": "", "to_library_id": "core:other"})]


def test_the_web_preloads_only_the_marks_modules() -> None:
    from web.backend import plugin_host

    pre = set(plugin_host._WEB_BACKEND_CORE_IMPORTS)
    assert {"domovoi.friend_houses.received_files", "domovoi.friend_houses.file_flags"} <= pre
    assert not {m for m in pre if m.startswith("domovoi.friend_houses.")} - {
        "domovoi.friend_houses.received_files", "domovoi.friend_houses.file_flags"}


# ─── a write that can't keep the mark is undone (review item 2) ───────────


def _break(monkeypatch, name: str) -> None:
    async def broken(*a, **k):
        raise RuntimeError("database gone")

    monkeypatch.setattr(rf, name, broken)


def test_a_zip_extract_or_import_whose_mark_fails_is_undone(house, monkeypatch) -> None:
    docs, usb = house["docs"], house["usb"]
    (docs / "theirs.txt").write_text("t")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("pack/a.txt", "a")
    (docs / "pack.zip").write_bytes(buf.getvalue())
    (usb / "x.pdf").write_bytes(b"%PDF")
    _mark("core:documents", "theirs.txt")
    _mark("core:documents", "pack.zip")
    _mark("removable:E", "x.pdf")
    before = sorted(p.name for p in docs.iterdir())
    for name in ("derive", "derive_into", "derive_tree"):
        _break(monkeypatch, name)
    with _client() as c:
        r = c.post("/api/files/compress", json={"library_id": "core:documents", "paths": ["theirs.txt"],
                                                 "device_id": DEV})
        assert r.status_code == 500
        r = c.post("/api/files/extract", json={"library_id": "core:documents", "path": "pack.zip", "device_id": DEV})
        assert r.status_code == 500
        r = c.post("/api/files/import", json={"source_library_id": "removable:E", "source_path": "x.pdf",
                                               "target_library_id": "core:documents", "target_path": "",
                                               "device_id": DEV})
        assert r.status_code == 500
    assert sorted(p.name for p in docs.iterdir()) == before


def test_a_move_whose_mark_fails_is_put_back(house, monkeypatch) -> None:
    docs = house["docs"]
    (docs / "theirs.txt").write_text("t")
    (docs / "elsewhere").mkdir()
    _mark("core:documents", "theirs.txt")
    _break(monkeypatch, "follow_move")
    with _client() as c:
        r = c.post("/api/files/move", json={"source_library_id": "core:documents", "paths": ["theirs.txt"],
                                             "target_library_id": "core:documents", "target_path": "elsewhere",
                                             "device_id": DEV})
    assert r.json()["moved"] == [] and "couldn't keep track" in r.json()["failed"][0]
    assert (docs / "theirs.txt").is_file() and not (docs / "elsewhere" / "theirs.txt").exists()
    assert ("core:documents", "theirs.txt") in _marks()


def test_an_extracted_program_keeps_its_flag(house) -> None:
    docs = house["docs"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("pack/setup.exe", b"MZ\x90\x00")
        z.writestr("pack/readme.txt", "hi")
    (docs / "pack.zip").write_bytes(buf.getvalue())
    _mark("core:documents", "pack.zip", "program")
    with _client() as c:
        saved = c.post("/api/files/extract", json={"library_id": "core:documents", "path": "pack.zip",
                                                    "device_id": DEV}).json()["saved"]
    marks = _marks()
    assert marks[("core:documents", f"{saved}/setup.exe")] == "program"
    assert marks[("core:documents", f"{saved}/readme.txt")] == "none"


def test_a_path_spelled_in_another_case_or_unicode_form_is_still_received(house) -> None:
    """Case-insensitive and Unicode-folding volumes (review item 5)."""
    import unicodedata

    docs = house["docs"]
    (docs / "From X").mkdir()
    nfc = unicodedata.normalize("NFC", "caf\u00e9.html")
    (docs / "From X" / nfc).write_text("<p>x</p>")
    _mark("core:documents", f"From X/{nfc}")
    nfd = unicodedata.normalize("NFD", "CAF\u00c9.HTML")

    async def look():
        async with session_scope() as s:
            return (await rf.lookup(s, "core:documents", f"from x/{nfd}"),
                    await rf.raw(s, "core:documents", f"FROM X/{nfc.upper()}"))

    found, raw = asyncio.run(look())
    assert found is not None and raw
    import sys

    if sys.platform in ("win32", "darwin"):
        # This disk opens the file under the other spelling: every gate holds.
        with _client() as c:
            r = c.get(f"/api/documents/doc/From%20X/{nfc.upper()}")
            assert r.status_code == 409


def test_co_editing_never_opens_a_received_document(house) -> None:
    docs = house["docs"]
    (docs / "From X").mkdir()
    (docs / "From X" / "page.html").write_text("<p>hi</p>")
    _mark("core:documents", "From X/page.html")
    with _client() as c:
        r = c.get("/api/collab/doc", params={"path": "From X/page.html"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "received_item"


# ─── F2: the house's readers stay away ────────────────────────────────────


def _png(path) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), (200, 10, 10)).save(path)


def test_no_thumbnail_is_made_for_a_received_picture_wherever_it_is(house, worker, monkeypatch) -> None:  # noqa: F811
    pics = house["pics"]
    _png(pics / "From The Smiths" / "x.png")
    _png(pics / "mine.png")
    _mark("core:pictures", "From The Smiths/x.png")
    opened = []
    real = images_api._write_thumb

    def spy(src, dest, edge):
        opened.append(src.name)
        return real(src, dest, edge)

    monkeypatch.setattr(images_api, "_write_thumb", spy)
    with _client() as c:
        for path in ("From The Smiths/x.png", "mine.png"):
            assert c.get("/api/images/thumb", params={"library_id": "core:pictures", "path": path}).status_code == 204
        asyncio.run(worker.drain())
        theirs = c.get("/api/images/thumb", params={"library_id": "core:pictures", "path": "From The Smiths/x.png"})
        mine = c.get("/api/images/thumb", params={"library_id": "core:pictures", "path": "mine.png"})
    assert opened == ["mine.png"]
    assert theirs.status_code == 204 and mine.status_code == 200
    # Moved out of its folder, it still gets none.
    (pics / "From The Smiths" / "x.png").rename(pics / "moved.png")
    asyncio.run(_follow("core:pictures", "From The Smiths/x.png", "core:pictures", "moved.png"))
    with _client() as c:
        c.get("/api/images/thumb", params={"library_id": "core:pictures", "path": "moved.png"})
        asyncio.run(worker.drain())
    assert opened == ["mine.png"]


async def _follow(*a) -> None:
    async with session_scope() as s:
        await rf.follow_move(s, *a)


def test_the_editors_parsers_and_printing_stay_away(house) -> None:
    docs = house["docs"]
    (docs / "From The Smiths").mkdir()
    for name, data in (("page.html", "<p>hi</p>"), ("sheet.csv", "a,b\n1,2\n"), ("own.html", "<p>own</p>")):
        (docs / "From The Smiths" / name).write_text(data)
    _mark("core:documents", "From The Smiths/page.html")
    _mark("core:documents", "From The Smiths/sheet.csv")
    with _client() as c:
        for url in ("/api/documents/doc/From%20The%20Smiths/page.html",
                    "/api/documents/sheet/From%20The%20Smiths/sheet.csv",
                    "/api/documents/export/doc/From%20The%20Smiths/page.html"):
            r = c.get(url)
            assert r.status_code == 409, (url, r.status_code)
            assert r.json()["detail"]["code"] == "received_item"
        assert c.get("/api/documents/doc/From%20The%20Smiths/own.html").status_code == 200
    from domovoi.printing import routes as print_routes

    with pytest.raises(Exception) as e:
        asyncio.run(print_routes._not_from_friend({"library_id": "core:other", "path": "From The Smiths/page.html"}))
    assert getattr(e.value, "status_code", None) == 409
    asyncio.run(print_routes._not_from_friend({"library_id": "core:documents", "path": "From The Smiths/own.html"}))


# ─── F7: nothing a friend sent renders on the dashboard's origin ──────────


ACTIVE = {"page.html": "<script>alert(1)</script>", "pic.svg": "<svg xmlns='http://www.w3.org/2000/svg'>"
          "<script>alert(1)</script></svg>", "feed.xml": "<?xml version='1.0'?><x/>"}


def _inert(r) -> None:
    assert r.status_code == 200, r.status_code
    assert r.headers.get("content-disposition", "").startswith("attachment"), r.headers
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("content-security-policy") == "sandbox"


def test_a_received_html_svg_or_xml_never_renders_on_the_dashboard(house) -> None:
    docs, pics = house["docs"], house["pics"]
    (docs / "From The Smiths").mkdir()
    for name, data in ACTIVE.items():
        (docs / "From The Smiths" / name).write_text(data)
        (pics / name).write_text(data)
        _mark("core:documents", f"From The Smiths/{name}")
        _mark("core:pictures", name)
    with _client() as c:
        for name in ACTIVE:
            # Files' download, through both doors into the folder, and by ticket.
            for lib in ("core:documents", "core:other"):
                _inert(c.get("/api/files/download", params={"library_id": lib, "path": f"From The Smiths/{name}"}))
            t = c.post("/api/files/download-ticket", json={"library_id": "core:other",
                                                           "path": f"From The Smiths/{name}"}).json()
            _inert(c.get(t["url"]))
            # Documents' raw serve.
            _inert(c.get(f"/api/documents/raw/From%20The%20Smiths/{name}"))
            # Images' raw serve: an SVG is a download; anything else isn't served at all.
            r = c.get("/api/images/raw", params={"library_id": "core:pictures", "path": name})
            if name.endswith(".svg"):
                _inert(r)
            else:
                assert r.status_code == 400
        # A folder's zip too.
        _inert(c.get("/api/files/download", params={"library_id": "core:documents", "path": "From The Smiths"}))


def test_the_text_routes_and_the_in_place_writes_stay_away(house) -> None:
    """Testing r17: GET /api/documents/text/... returned a received file's
    text with 200. Every /text route, the drawings reader and every write
    that rewrites a file in place now refuse a received file (make your
    own copy first); the house's own files are unchanged."""
    docs = house["docs"]
    (docs / "From The Smiths").mkdir()
    for name, data in (("note.txt", "secret plans"), ("own.txt", "mine"), ("scene.svg", "<svg/>")):
        (docs / "From The Smiths" / name).write_text(data)
    _mark("core:documents", "From The Smiths/note.txt")
    _mark("core:documents", "From The Smiths/scene.svg")
    with _client() as c:
        r = c.get("/api/documents/text/From%20The%20Smiths/note.txt")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "received_item"
        assert "secret plans" not in r.text
        r = c.put("/api/documents/text/From%20The%20Smiths/note.txt", json={"text": "changed"},
                  headers={"X-Requested-With": "x"})
        assert r.status_code == 409, r.text
        r = c.post("/api/documents/drawings/read", json={"rel_path": "From The Smiths/scene.svg"})
        assert r.status_code == 409, r.text
        assert c.get("/api/documents/text/From%20The%20Smiths/own.txt").status_code == 200
    assert (docs / "From The Smiths" / "note.txt").read_text() == "secret plans"
