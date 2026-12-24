"""``python -m domovoi.doc_sandbox``: does the locked-down unit work here?

Run as the service user by scripts/linux/doc-sandbox.sh, against the check's
own socket (``DOMOVOI_DOCWORKER_SOCKET``). It runs one tiny REAL job of each
kind the unit serves, through the same code the house uses: a pass is what
makes the house refuse to read any other way. Exit 0 when they all work;
otherwise 1, with the reason on one line.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import zipfile
from pathlib import Path

from domovoi import doc_sandbox

#: For all the jobs together (they take seconds; doc-sandbox.sh allows 120, and
#: tries a few times inside the update unit's 30 minutes).
TIMEOUT_SEC = 100.0
WORD = "boiler"
_ODF = "urn:oasis:names:tc:opendocument:xmlns:"


def make_odt(path: Path) -> None:
    """The smallest OpenDocument text the reader takes."""
    content = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<office:document-content xmlns:office="%soffice:1.0" xmlns:text="%stext:1.0" '
               'office:version="1.2"><office:body><office:text><text:p>%s</text:p></office:text>'
               '</office:body></office:document-content>') % (_ODF, _ODF, WORD)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", content)


async def jobs(d: Path, step: list[str]) -> None:
    """The jobs; ``step[0]`` names the one under way. Raises when one fails."""
    from openpyxl import Workbook

    from domovoi.doc_extract import runner as reader
    from domovoi.printing import render
    from domovoi.richdoc import runner as word
    from domovoi.scan_reader import pages

    async def no_scan_text(_path: Path) -> None:
        return None

    reader.scan_text = no_scan_text  # no database for a made-up file

    step[0] = "reading a text file"
    (d / "a.txt").write_text(WORD + "\n", encoding="utf-8")
    assert WORD in str((await reader.extract(d / "a.txt", "txt"))["parts"])

    step[0] = "reading a spreadsheet"
    book = Workbook()
    book.active.append(["item", WORD])
    book.save(d / "a.xlsx")
    assert WORD in str((await reader.extract(d / "a.xlsx", "xlsx"))["parts"])

    step[0] = "making a Word copy"
    copy = await word.to_docx("<p>%s</p>" % WORD)
    assert copy[:2] == b"PK"

    step[0] = "reading a Word document"
    (d / "a.docx").write_bytes(copy)
    assert WORD in str((await reader.extract(d / "a.docx", "docx"))["parts"])

    step[0] = "reading an OpenDocument file"
    make_odt(d / "a.odt")
    assert WORD in str((await reader.extract(d / "a.odt", "odt"))["parts"])

    step[0] = "drawing a page to print"
    with render.Workdir() as w:
        w.input().write_text(WORD + "\n", encoding="utf-8")
        made = await render.prepare(w, kind="text", paper=[612, 792], title="check", pages=None)
        assert made["pages_total"] == 1 and made["thumbs"]
        await render.output(w, format="pwg", pages=None, dpi=75, paper=[612, 792], gray=True)
        assert w.output().stat().st_size > 0

        step[0] = "reading a PDF"
        (d / "a.pdf").write_bytes((w.path / "doc.pdf").read_bytes())
    assert WORD in str((await reader.extract(d / "a.pdf", "pdf"))["parts"])

    step[0] = "drawing a scan page"
    assert await pages.count(d / "a.pdf") == 1
    png = await pages.render(d / "a.pdf", 1, d / "page.png", dpi=72)
    assert png.read_bytes()[:4] == b"\x89PNG"

    (d / "a.md").write_text("# %s\n\n- one\n" % WORD, encoding="utf-8")
    (d / "a.csv").write_text("item,%s\n" % WORD, encoding="utf-8")
    for label, kind, source in (("a picture", "image", png), ("a table", "table", d / "a.csv"),
                                ("a spreadsheet", "table", d / "a.xlsx"), ("a note", "markdown", d / "a.md")):
        step[0] = "printing " + label
        with render.Workdir() as w:
            w.input().write_bytes(source.read_bytes())
            made = await render.prepare(w, kind=kind, paper=[612, 792], title="check", pages=None,
                                        ext=source.suffix)
            assert made["pages_total"] >= 1


async def check() -> str:
    if doc_sandbox.socket_path() is None:
        return "its socket is not there"
    doc_sandbox.checking = True
    step = ["starting"]
    with tempfile.TemporaryDirectory(prefix="domovoi-doccheck-") as tmp:
        try:
            await asyncio.wait_for(jobs(Path(tmp), step), timeout=TIMEOUT_SEC)
        except asyncio.TimeoutError:
            return "%s took too long" % step[0]
        except Exception as e:  # noqa: BLE001 — any failure means "not here"
            why = doc_sandbox.last_why or "%s: %s" % (type(e).__name__, str(e)[:120])
            return "%s did not work (%s)" % (step[0], " ".join(why.split()))
        finally:
            doc_sandbox.checking = False
    return ""


def main() -> int:
    why = asyncio.run(check())
    if why:
        print(why)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
