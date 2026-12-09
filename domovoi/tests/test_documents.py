"""Tests for the homegrown Documents suite (web/backend/api/documents.py).

Three concerns:
  * Containment — every path resolves inside documents_dir; traversal /
    absolute paths are rejected (the music.py:349-367 pattern).
  * The homegrown editors' data paths — text read/write, the sheet grid
    round-trip (.csv values + .xlsx formulas via openpyxl), and category
    routing for the list view.
  * Exports — markdown → .docx (python-docx) and sheet → csv/xlsx.
"""

from __future__ import annotations

import io
import zipfile

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from domovoi.config import settings
from domovoi.tests.auth_testkit import install_fake_db
from web.backend.api import documents as docs
from web.backend.main import app


@pytest.fixture(autouse=True)
def _pre_setup_install(monkeypatch):
    """Every route here now wears an auth gate (WEB-2), and those gates
    ask the database who the caller is. This module is about DOCUMENT
    behaviour, not about auth, so the primitives are faked to a fresh
    install (no admin password yet ⇒ the pre-setup grace) and the tests
    stay DB-free rather than growing a ``requires_db`` skip. Who may call
    what is proven in test_web_media_auth.py."""
    install_fake_db(monkeypatch, admin=False)


@pytest.fixture
def docs_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "documents_dir", str(tmp_path))
    return tmp_path


def _client():
    return TestClient(app, headers={"X-Requested-With": "domovoi-tests"})


# ─── Containment ────────────────────────────────────────────────────
def test_safe_target_accepts_plain_name(docs_dir):
    target = docs._safe_target("report.md")
    assert target == (docs_dir / "report.md").resolve()


def test_safe_target_rejects_parent_traversal(docs_dir):
    with pytest.raises(HTTPException) as ei:
        docs._safe_target("../../etc/passwd")
    assert ei.value.status_code == 400


def test_safe_target_rejects_absolute_escape(docs_dir):
    outside = docs_dir.parent / "somewhere_else" / "x.md"
    with pytest.raises(HTTPException) as ei:
        docs._safe_target(str(outside))
    assert ei.value.status_code == 400


def test_safe_target_rejects_empty(docs_dir):
    with pytest.raises(HTTPException):
        docs._safe_target("")


def test_rel_of_roundtrips(docs_dir):
    t = docs._safe_target("a.md")
    assert docs._rel_of(t) == "a.md"


# ─── Category routing ───────────────────────────────────────────────
def test_doc_category_routing():
    assert docs._doc_category(".md") == "doc"
    # The live document editor opens formatted documents and Word too.
    assert docs._doc_category(".html") == "doc"
    assert docs._doc_category(".htm") == "doc"
    assert docs._doc_category(".docx") == "doc"
    assert docs._doc_category(".xlsx") == "sheet"
    assert docs._doc_category(".csv") == "sheet"
    assert docs._doc_category(".doc") == "download"
    assert docs._doc_category(".odt") == "download"
    assert docs._doc_category(".xls") == "download"
    assert docs._doc_category(".ods") == "download"
    assert docs._doc_category(".excalidraw") == "drawing"
    assert docs._doc_category(".pdf") == "newtab"
    assert docs._doc_category(".png") == "newtab"
    assert docs._doc_category(".txt") == "text"
    assert docs._doc_category(".weird") == "text"


# ─── Create / list ──────────────────────────────────────────────────
def test_create_doc_defaults_to_a_formatted_document(docs_dir):
    with _client() as c:
        r = c.post("/api/documents/create", json={"name": "notes", "kind": "doc"})
        md = c.post("/api/documents/create", json={"name": "plain.md", "kind": "doc"})
    assert r.status_code == 200
    body = r.json()
    assert body["rel_path"] == "notes.html"
    assert body["category"] == "doc"
    text_ = (docs_dir / "notes.html").read_text(encoding="utf-8")
    # A whole, self-contained page: it opens as a document in any browser.
    assert text_.startswith("<!DOCTYPE html>") and "<style>" in text_
    assert "<title>notes</title>" in text_
    # Naming it .md still makes a markdown document.
    assert md.json()["rel_path"] == "plain.md"
    assert (docs_dir / "plain.md").read_bytes() == b""


def test_create_word_doc_is_a_real_docx(docs_dir):
    with _client() as c:
        r = c.post("/api/documents/create", json={"name": "letter.docx", "kind": "doc"})
    assert r.json()["rel_path"] == "letter.docx" and r.json()["category"] == "doc"
    from docx import Document

    Document(docs_dir / "letter.docx")  # opens cleanly


def test_create_sheet_is_valid_xlsx(docs_dir):
    with _client() as c:
        r = c.post("/api/documents/create", json={"name": "budget", "kind": "sheet"})
    assert r.json()["rel_path"] == "budget.xlsx"
    from openpyxl import load_workbook

    wb = load_workbook(docs_dir / "budget.xlsx")
    assert wb.worksheets  # opens cleanly


def test_list_tags_categories(docs_dir):
    (docs_dir / "a.md").write_text("# hi", encoding="utf-8")
    (docs_dir / "b.csv").write_text("1,2", encoding="utf-8")
    (docs_dir / "word.docx").write_bytes(b"pk")
    (docs_dir / "legacy.doc").write_bytes(b"\xd0\xcf")  # OLE2, as a real .doc starts
    (docs_dir / "c.html").write_text("<p>hi</p>", encoding="utf-8")
    with _client() as c:
        rows = {r["rel_path"]: r for r in c.get("/api/documents/").json()}
    assert rows["a.md"]["category"] == "doc"
    assert rows["b.csv"]["category"] == "sheet"
    assert rows["word.docx"]["category"] == "doc"
    assert rows["c.html"]["category"] == "doc"
    assert rows["legacy.doc"]["category"] == "download"


# ─── Sheet grid round-trip ──────────────────────────────────────────
def test_sheet_csv_roundtrip(docs_dir):
    (docs_dir / "t.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    with _client() as c:
        got = c.get("/api/documents/sheet/t.csv").json()
        assert [[cell["v"] for cell in row] for row in got["rows"]] == [["a", "b"], ["1", "2"]]

        r = c.put("/api/documents/sheet/t.csv", json={"rows": [
            [{"v": "x"}, {"v": "9"}],
            [{"f": "=SUM(B1)"}, None],
        ]})
        assert r.status_code == 200
    text_ = (docs_dir / "t.csv").read_text(encoding="utf-8")
    assert text_.splitlines() == ["x,9", "=SUM(B1),"]


def test_sheet_xlsx_roundtrip_keeps_formulas(docs_dir):
    with _client() as c:
        c.post("/api/documents/create", json={"name": "calc", "kind": "sheet"})
        r = c.put("/api/documents/sheet/calc.xlsx", json={"rows": [
            [{"v": "3"}, {"v": "4"}, {"f": "=SUM(A1:B1)"}],
        ]})
        assert r.status_code == 200
        got = c.get("/api/documents/sheet/calc.xlsx").json()
    row = got["rows"][0]
    assert row[0]["v"] == "3" and row[1]["v"] == "4"
    assert row[2]["f"] == "=SUM(A1:B1)"


def test_sheet_unsupported_type_415(docs_dir):
    (docs_dir / "old.xls").write_bytes(b"\xd0\xcf")
    with _client() as c:
        assert c.get("/api/documents/sheet/old.xls").status_code == 415


# ─── Exports ────────────────────────────────────────────────────────
def test_export_markdown_to_docx(docs_dir):
    (docs_dir / "doc.md").write_text(
        "# Title\n\nSome **bold** and *italic* text.\n\n- one\n- two\n\n"
        "```\ncode here\n```\n",
        encoding="utf-8",
    )
    with _client() as c:
        r = c.get("/api/documents/export/doc/doc.md", params={"fmt": "docx"})
    assert r.status_code == 200
    assert "wordprocessingml" in r.headers["content-type"]
    assert 'filename="doc.docx"' in r.headers["content-disposition"]
    # It's a real docx: python-docx can open it and the heading survived.
    from docx import Document

    d = Document(io.BytesIO(r.content))
    texts = [p.text for p in d.paragraphs]
    assert "Title" in texts
    assert any("bold" in t for t in texts)


@pytest.mark.parametrize("sep", ["\n", "\r", "\u2028"])
def test_export_of_a_very_long_text_file_is_refused_before_building(docs_dir, monkeypatch, sep):
    from domovoi.richdoc import runner

    built: list[str] = []

    async def _build(markup, title="", **kw):
        built.append(markup)
        return b""

    monkeypatch.setattr(runner, "to_docx", _build)
    (docs_dir / "long.txt").write_bytes(("a" + sep).encode("utf-8") * docs.DOCX_MAX_LINES)
    with _client() as c:
        r = c.get("/api/documents/export/doc/long.txt", params={"fmt": "docx"})
    assert r.status_code == 413
    assert built == []


def test_markdown_word_copy_is_built_in_the_worker_process(docs_dir, monkeypatch):
    from domovoi.richdoc import runner

    asked: list[dict] = []

    async def _build(markup, title="", **kw):
        asked.append({"markup": markup, **kw})
        return b"docx"

    monkeypatch.setattr(runner, "to_docx", _build)
    (docs_dir / "n.md").write_bytes(b"# Hi\n")
    with _client() as c:
        r = c.get("/api/documents/export/doc/n.md", params={"fmt": "docx"})
    assert r.status_code == 200 and r.content == b"docx"
    assert asked == [{"markup": "# Hi\n", "kind": "markdown"}]


def test_sheet_read_and_export_parse_off_the_event_loop(docs_dir, monkeypatch):
    from domovoi import executors

    real = executors.run
    pools: list[str] = []

    async def _run(name, fn, *args, **kw):
        pools.append(name)
        return await real(name, fn, *args, **kw)

    monkeypatch.setattr(executors, "run", _run)
    (docs_dir / "p.csv").write_bytes(b"a,b\n1,2\n")
    with _client() as c:
        assert c.get("/api/documents/sheet/p.csv").status_code == 200
        assert c.get("/api/documents/export/sheet/p.csv", params={"fmt": "xlsx"}).status_code == 200
    assert pools == ["sheets", "sheets"]


def test_a_csv_past_the_read_limit_shows_its_first_rows(docs_dir, monkeypatch):
    monkeypatch.setattr(docs, "_SHEET_READ_MAX_CSV_BYTES", 64)
    (docs_dir / "big.csv").write_bytes(b"".join(b"row%d,x\n" % i for i in range(100)))
    with _client() as c:
        rows = c.get("/api/documents/sheet/big.csv").json()["rows"]
    assert 0 < len(rows) < 100 and rows[0][0]["v"] == "row0"
    assert all(len(r) == 2 and r[1]["v"] == "x" for r in rows)     # no partial last line


def test_export_sheet_csv_and_xlsx(docs_dir):
    (docs_dir / "t.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    with _client() as c:
        csv_r = c.get("/api/documents/export/sheet/t.csv", params={"fmt": "csv"})
        xlsx_r = c.get("/api/documents/export/sheet/t.csv", params={"fmt": "xlsx"})
    assert csv_r.status_code == 200
    assert csv_r.text.splitlines() == ["a,b", "1,2"]
    assert xlsx_r.status_code == 200
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(xlsx_r.content))
    ws = wb.worksheets[0]
    assert ws["A1"].value == "a" and ws["B2"].value == 2


# ─── Text editor + raw + zip (retained surface) ─────────────────────
def test_text_roundtrip_and_binary_guard(docs_dir):
    (docs_dir / "n.txt").write_text("hello", encoding="utf-8")
    (docs_dir / "blob.bin").write_bytes(b"\x00\xff\x00\xff")
    with _client() as c:
        ok = c.get("/api/documents/text/n.txt").json()
        assert ok["text"] == "hello"
        w = c.put("/api/documents/text/n.txt", json={"text": "changed"})
        assert w.status_code == 200
        assert (docs_dir / "n.txt").read_text(encoding="utf-8") == "changed"
        binary = c.get("/api/documents/text/blob.bin")
        assert binary.status_code == 415
        assert binary.json()["reason"] == "binary"


def test_a_big_zip_is_written_to_a_temp_file_not_memory(docs_dir, monkeypatch):
    """OPS-5: the bulk download used to build the whole archive in an
    io.BytesIO. It now goes into a temporary file, written a block at a
    time, sent from there with the same headers, and the file is gone
    once sent. The archive is still right: every file, same-name files
    from two folders both kept, an escaping or missing path skipped."""
    import os
    import tempfile

    big = [os.urandom(3 * 1024 * 1024) for _ in range(3)]   # incompressible
    (docs_dir / "sub").mkdir()
    (docs_dir / "one.bin").write_bytes(big[0])
    (docs_dir / "two.bin").write_bytes(big[1])
    (docs_dir / "sub" / "one.bin").write_bytes(big[2])
    (docs_dir / "note.md").write_text("small", encoding="utf-8")

    made: list = []
    writes: list[int] = []
    real = tempfile.TemporaryFile

    def recording(*a, **k):
        f = real(*a, **k)
        made.append(f)
        write = f.write

        def counted(b):
            writes.append(len(b))
            return write(b)

        f.write = counted
        return f

    monkeypatch.setattr(docs.tempfile, "TemporaryFile", recording)
    with _client() as c:
        z = c.post("/api/documents/download-zip", json={
            "rel_paths": ["one.bin", "two.bin", "sub/one.bin", "note.md", "../escape.md", "missing.md"],
        })
    assert z.status_code == 200, z.text
    assert z.headers["content-type"] == "application/zip"
    assert z.headers["content-disposition"] == 'attachment; filename="documents.zip"'
    assert int(z.headers["content-length"]) == len(z.content) > 9 * 1024 * 1024
    # One temp file, written in blocks (never the 9 MB archive in one go),
    # and closed (so deleted) after the answer.
    assert len(made) == 1 and made[0].closed
    # (a little over the archive's size: each member's header is written
    # again once its sizes are known)
    assert writes and max(writes) < 1024 * 1024 and sum(writes) >= len(z.content)
    if isinstance(made[0].name, str):
        assert not os.path.exists(made[0].name)
    arc = zipfile.ZipFile(io.BytesIO(z.content))
    assert sorted(arc.namelist()) == ["note.md", "one (2).bin", "one.bin", "two.bin"]
    assert arc.read("one.bin") == big[0] and arc.read("two.bin") == big[1]
    assert arc.read("one (2).bin") == big[2] and arc.read("note.md") == b"small"
    assert arc.testzip() is None


def test_an_empty_zip_selection_leaves_no_temp_file(docs_dir, monkeypatch):
    import tempfile

    made: list = []
    real = tempfile.TemporaryFile

    def recording(*a, **k):
        made.append(real(*a, **k))
        return made[-1]

    monkeypatch.setattr(docs.tempfile, "TemporaryFile", recording)
    with _client() as c:
        z = c.post("/api/documents/download-zip", json={"rel_paths": ["missing.md", "../x.md"]})
    assert z.status_code == 404
    assert len(made) == 1 and made[0].closed


def test_zip_and_delete(docs_dir):
    (docs_dir / "a.md").write_text("a", encoding="utf-8")
    (docs_dir / "b.md").write_text("b", encoding="utf-8")
    with _client() as c:
        z = c.post("/api/documents/download-zip", json={"rel_paths": ["a.md", "b.md"]})
        assert z.status_code == 200
        names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
        assert sorted(names) == ["a.md", "b.md"]

        d = c.post("/api/documents/delete", json={"rel_paths": ["a.md", "missing.md"]})
        body = d.json()
        assert body["deleted"] == ["a.md"] and body["failed"] == ["missing.md"]
        assert not (docs_dir / "a.md").exists()
