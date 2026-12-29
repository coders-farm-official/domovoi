"""Documents API — the homegrown offline Documents / Spreadsheets / Drawings
suite.

Web-owned feature (no domovoi handler, no ``requires_network`` contract).
Storage is ONE flat ``documents_dir``; the pages are filtered VIEWS by
extension, never separate stores. Three in-app editors, all homegrown or
in-page — the OnlyOffice/Collabora sidecar containers are retired (no
iframes, no JWT/WOPI handshakes, no per-file engine locks):

  * **Doc editor** (web/static/doc_editor.jsx) — a live word-processor
    editor (Tiptap, vendored). New documents are formatted documents:
    one self-contained ``.html`` page each (domovoi/richdoc), sanitised
    here on every load and save; ``.md`` opens and saves as markdown;
    ``.docx`` converts on open and, if the person keeps it as Word, on
    save. Routes: ``/doc`` (GET/PUT), ``/doc-save-as``, ``/convert/docx``.
  * **Sheet editor** (web/static/sheet_editor.jsx) — vendored Univer
    (open-source core, Apache-2.0) with client-side formula evaluation.
    Reads and writes the whole workbook (.xlsx: every sheet, formatting,
    merges, sizes, frozen panes; .csv: values) through the ``/workbook``
    endpoints and :mod:`web.backend.api.sheet_workbook` (openpyxl; a save
    updates the existing file in place). The older ``/sheet`` grid
    endpoints serve the phone app's own grid editor. Export to .csv/.xlsx
    via ``/export/sheet``.
  * **Excalidraw** — in-page React lib, unchanged (.excalidraw scenes).

Legacy office formats (.doc/.odt/.rtf and .xls/.ods) are stored,
listed, uploaded, and downloaded — but not edited in-app (category
``download``).

EVERY served/saved path is validated inside ``documents_dir`` via the same
realpath / ``relative_to()`` containment check ``music.py`` uses.

**Trust posture (WEB-2, revised 2026-09-24): saving is a household action,
deleting is an admin action.** Writing a document, a spreadsheet or a
drawing is ordinary daily use — the household does it from a phone, a
tablet or the dashboard — so it asks only for the household credential.
Destroying one, or taking a copy of the whole folder in a single request,
answers to the operator.

* **reads** (list, text, sheet, raw, export, drawing load) take the DEVICE
  READ tier — a household client presenting ``X-Device-Token``, an admin,
  the dashboard cookie, or ``?device_token=`` for the URLs a browser
  fetches itself;
* **saves** (create, upload, text/sheet save, drawing save) take the
  DEVICE tier: a valid ``X-Device-Token`` or an admin Bearer. The
  dashboard cookie ALONE is still refused (403) — that split is the CSRF
  backstop, not a statement about who owns the folder — and a mutation
  never reads ``?device_token=``;
* **``/delete`` and the bulk ``/download-zip``** take the ADMIN tier:
  ``Authorization: Bearer``, never the cookie alone. Delete is the verb
  that destroys something; ``/download-zip`` is the one request that turns
  "can read the library" into "holds a copy of the library".

All three keep the pre-setup grace, so a fresh install's first-run flow
works before an admin password exists. Every mutating ``/api/*`` route
also keeps the ``X-Requested-With`` requirement enforced by middleware
ahead of auth: device tier is not cross-site-form-reachable.

**A tier is not a licence, and there are TWO DOORS into this folder.**
Two things follow from the tier change, and both are enforced below
rather than assumed:

* **A save writes only what its editor edits.** ``PUT /text`` writes the
  kinds of file the text/markdown editor opens, ``PUT /sheet`` writes
  ``.xlsx``/``.csv``, ``/drawings/write`` writes ``.excalidraw``/``.svg``
  — each refuses anything else with 415/400 and touches nothing on disk.
  Without that, "a household device may save a document" would really
  mean "a household device may overwrite any file in the operator's
  ``~/Documents`` with arbitrary text", which is a delete with extra
  steps and is NOT what was decided. ``documents_dir`` defaults to the
  operator's real ``~/Documents``, and one household token is shared by
  every paired phone, tablet and satellite, so the guard is the
  difference between saving and shredding.
* **This router and** :mod:`web.backend.api.files` **write into the same
  directory** (``core:documents``), so they must enforce the same rules
  or the weaker door sets the policy for both. The per-device write
  block, the admin-write library list and the library's ``editable``
  flag come from
  :func:`web.backend.api.files.assert_documents_write_allowed`; the
  secret-shaped-name filter is the shared
  :func:`web.backend.api.files_security.is_sensitive_name`. Both are
  CALLED, not copied — a copy drifts, and the drift is what let a device
  blocked in Settings → Phones & browsers keep writing here.
"""

from __future__ import annotations

import asyncio
import codecs
import csv
import errno
import functools
import glob
import io
import logging
import mimetypes
import os
import re
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field

from domovoi import executors, richdoc
from domovoi.admin_auth import (
    require_admin_mutation,
    require_device,
    require_device_media,
    require_device_read,
)
from domovoi.config import settings as core_settings
from domovoi.doc_extract import safe
from domovoi.signin_first import SignInBeforeBodyRoute
from web.backend.api.csrf_guard import require_requested_with
from web.backend.api.files_security import (
    assert_storable,
    entry_names,
    is_sensitive_name,
    os_error_detail,
    unstorable_reason,
)
from web.backend.api.inline_serve import disposition_for, inert_headers
from web.backend.api import listing_cache
from web.backend import sheet_queue, sheet_runner
from web.backend.api import sheet_workbook

log = logging.getLogger(__name__)

# The three tiers this router serves under, as reusable dependency lists.
# ``DAILY`` reads, ``DEVICE`` saves, ``ADMIN`` deletes (or hands back an
# archive of the whole folder). A household device holds DEVICE; only the
# operator holds ADMIN.
DAILY = [Depends(require_device_read)]
# Loaded BY URL (an <img>/<video>/<audio>, window.open or a download
# link): the media gate, the only one that also takes the read-only media
# cookie (R7F-WEB-2, pinned in domovoi/tests/test_media_cookie.py).
MEDIA = [Depends(require_device_media)]
DEVICE = [Depends(require_device)]
ADMIN = [Depends(require_admin_mutation)]

router = APIRouter(prefix="/api/documents", tags=["documents"], route_class=SignInBeforeBodyRoute)


# ─── File-type views ────────────────────────────────────────────────
# The Documents ("doc") view is the CATCH-ALL: every file not claimed by
# the Spreadsheets or Drawings views, each routed to the right open-action
# by ``_doc_category`` below. Sheet/drawing views stay narrow (exact-ext).
_DOC_EXTS = frozenset({".html", ".htm", ".docx", ".doc", ".odt", ".rtf", ".txt", ".md"})
_SHEET_EXTS = frozenset({".xlsx", ".xls", ".ods", ".csv"})
_DRAWING_EXTS = frozenset({".excalidraw", ".svg"})

# Office word-processor types. .docx opens in the document editor
# (converted on open, ``_RICH_EDITOR_EXTS``); the others are stored and
# served, not edited in-app.
_OFFICE_WP_EXTS = frozenset({".docx", ".doc", ".odt", ".rtf"})

# Formatted documents: the editor's own files (one self-contained HTML
# page each, domovoi.richdoc). People see them as "Document".
_FORMATTED_EXTS = frozenset({".html", ".htm"})

# Everything the live document editor opens and saves: formatted
# documents, markdown, and Word (.docx, converted on open and on save).
_RICH_EDITOR_EXTS = _FORMATTED_EXTS | frozenset({".md", ".markdown", ".docx"})

# Sheet types the homegrown editor can actually round-trip.
_EDITABLE_SHEET_EXTS = frozenset({".xlsx", ".csv"})

# Markdown types the doc editor opens with preview + export.
_MARKDOWN_EXTS = frozenset({".md", ".markdown"})

# Types that open raw in a NEW BROWSER TAB (PDFs + images).
_IMAGE_EXTS = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".avif", ".svg"}
)
_NEWTAB_EXTS = _IMAGE_EXTS | {".pdf"}

# Known-text extensions the in-app text editor previews confidently. Any
# UNRECOGNIZED type also routes to "text" and is probed via GET /text —
# which falls back gracefully (415 binary/too_large) when it can't decode.
_TEXT_EXTS = frozenset(
    {
        ".txt", ".md", ".markdown", ".rst",
        ".json", ".csv", ".tsv", ".log",
        ".yaml", ".yml", ".ini", ".toml", ".conf", ".cfg",
        ".xml", ".html", ".htm", ".css",
        ".js", ".jsx", ".ts", ".tsx", ".py", ".sh", ".bash", ".ps1",
        ".sql", ".c", ".h", ".cpp", ".java", ".go", ".rs",
    }
)

_KIND_EXTS: dict[str, frozenset[str]] = {
    "doc": _DOC_EXTS,
    "sheet": _SHEET_EXTS,
    "drawing": _DRAWING_EXTS,
}

# Exts claimed by the other two views — excluded from the doc catch-all.
_NON_DOC_EXTS = _SHEET_EXTS | _DRAWING_EXTS

# Cap on the in-app text editor's read size — bigger than this and we
# tell the UI to fall back to Download/Open-raw rather than stream MBs of
# text into a textarea.
_TEXT_MAX_BYTES = 2 * 1024 * 1024

# Sheet-grid bounds — the homegrown editor is for household spreadsheets,
# not data warehouses. Reads truncate to this window; writes reject beyond.
_SHEET_MAX_ROWS = 1000
_SHEET_MAX_COLS = 60
#: The most of a .csv the grid read looks at: the window above fits in far
#: less, and a file past it shows its first rows, as a long one always did.
_SHEET_READ_MAX_CSV_BYTES = 8 * 1024 * 1024


def _doc_category(ext: str) -> str:
    """How the unified Documents page should open a file of this extension.

      * ``"doc"``      → the live document editor (formatted documents
                         .html/.htm, markdown .md, Word .docx).
      * ``"sheet"``    → homegrown spreadsheet editor (.xlsx/.csv).
      * ``"drawing"``  → in-page Excalidraw editor (.excalidraw scenes).
      * ``"newtab"``   → open the raw endpoint in a new tab (PDFs, images).
      * ``"download"`` → legacy office formats — save-to-device only.
      * ``"text"``     → in-app text editor (known text OR unrecognized;
                         the /text endpoint decides if it's really editable).
    """
    ext = ext.lower()
    if ext in _RICH_EDITOR_EXTS:
        return "doc"
    if ext in _EDITABLE_SHEET_EXTS:
        return "sheet"
    if ext in _OFFICE_WP_EXTS or ext in (".xls", ".ods"):
        return "download"
    if ext == ".excalidraw":
        return "drawing"
    if ext in _NEWTAB_EXTS:
        return "newtab"
    return "text"


# ─── Containment (reuse of the music.py:349-367 pattern) ────────────
def _documents_dir() -> Path:
    return Path(core_settings.documents_dir).expanduser().resolve(strict=False)


# "C:/x", "c:x" (drive-relative) and "//server/share" (UNC) — all forms that
# a naive join would let escape, or silently reinterpret, depending on OS.
_DRIVE_QUALIFIED_RE = re.compile(r"^(?:[A-Za-z]:|//)")


def _safe_target(rel_path: str) -> Path:
    """Resolve ``rel_path`` inside ``documents_dir`` or 400.

    Same realpath / ``relative_to()`` containment check music.py uses.
    ``rel_path`` is documents-dir-relative; absolute and drive-qualified
    inputs are rejected outright, and ``..`` traversal is caught by the
    post-resolve ``relative_to``.

    The absolute check has to be EXPLICIT rather than relying on the join
    to escape the base, because that only worked on Windows: there a
    ``C:/...`` input keeps its drive and replaces the base, so
    ``relative_to`` raised — but on POSIX ``lstrip("/")`` turns ``/etc/x``
    into the relative ``etc/x``, which lands *inside* the base and passes
    the containment check. Containment held either way, but the caller got
    a silent reinterpretation on Linux and a 400 on Windows for identical
    input. Reject up front so both platforms behave the same.
    """
    if not rel_path or rel_path.strip() == "":
        raise HTTPException(status_code=400, detail="empty document path")
    normalized = rel_path.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_QUALIFIED_RE.match(normalized):
        raise HTTPException(
            status_code=400,
            detail=(
                f"refusing path {rel_path!r}: document paths are relative to "
                f"DOCUMENTS_DIR, not absolute."
            ),
        )
    # Normalise before deciding, and refuse what cannot be normalised. Three
    # shapes reach the filesystem as a DIFFERENT path than the one named, and
    # every gate below this line is asking about the name that was sent:
    # a control character (which ``stat()`` answers with an exception, i.e. an
    # unhandled 500), an NTFS stream separator (``tax.pdf:stash.md`` wrote
    # bytes nothing could list while the extension gate read ``.md``), and a
    # trailing dot or space (``.env.`` landed on disk as ``.env``). See
    # files_security.unstorable_reason.
    assert_storable(normalized)
    cleaned = normalized
    base = _documents_dir()
    target = (base / cleaned).resolve(strict=False)
    try:
        target.relative_to(base)
    except ValueError:
        # Name neither the server's Documents folder (F-034: "..%2Fx"
        # answered with its absolute path) nor the path that was sent
        # (R8-MAIN151-1: no refusal repeats what was sent). The log has
        # both, as music's refusal does (WEB-16).
        log.warning("refusing document path %r: not inside DOCUMENTS_DIR (%r)",
                    rel_path, core_settings.documents_dir)
        raise HTTPException(
            status_code=400,
            detail="That path is not inside the Documents folder.",
        )
    # A name the folders do not hold, reached by another name of the file
    # (a short name such as ``ID_ED2~1``), would slip every name rule
    # (R8M-ARCHIVES-1): refused as the Files door refuses it.
    if entry_names(base, cleaned.split("/")) is None:
        raise HTTPException(status_code=404, detail="not found")
    return target


def _rel_of(target: Path) -> str:
    """The POSIX-style rel_path (documents_dir-relative) for a resolved
    target."""
    return target.relative_to(_documents_dir()).as_posix()


def _withheld(rel_path: str, target: Path) -> bool:
    """True when a READ must pretend this file does not exist (WEB-14).

    ``/api/files`` hides secret-shaped names (``.env``, ``*.pem``,
    ``*.key``, ``*.p12``, ``pairing_token``, ``setup-code.txt``, …) from
    every listing, download and zip; this router used to apply the filter
    only when SAVING, so the same ``~/Documents/id_rsa.pem`` the Files
    page withholds was listed here and served by ``/raw``. Every segment
    is asked about — the path as sent and as it resolved — so neither a
    folder called ``tls`` nor a harmless-looking link to a key gets one
    through.
    """
    segments = [seg for seg in rel_path.replace("\\", "/").split("/") if seg]
    try:
        segments += list(target.relative_to(_documents_dir()).parts)
    except ValueError:  # pragma: no cover — _safe_target guarantees containment
        return True
    return any(is_sensitive_name(seg) for seg in segments)


def _readable_target(rel_path: str) -> Path:
    """:func:`_safe_target` for a READ: the same containment, plus a
    ``404`` for a secret-shaped name — the answer ``/api/files`` gives for
    the same file, so the two doors into this folder agree on reads as
    they already did on writes."""
    target = _safe_target(rel_path)
    if _withheld(rel_path, target):
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    return target


#: What the editor answers for a file marked as received from a friend
#: house (FRIEND-SHARES 2.4 step 3, security F2).
RECEIVED_NOT_OPENED = ("This file came from a friend's house, so Domovoi doesn't open it here. "
                       "Download it, or make your own copy first.")


async def _not_received(target: Path) -> None:
    """409 while ``target`` is marked as received and its bytes are the
    friend's: the house's own parsers (formatted documents, sheets,
    workbooks, exports) don't read it. The browser still can (``/raw``,
    under the inline allowlist), and "Make my own copy" lifts it."""
    from domovoi.friend_houses import received_files

    from web.backend.api.files_security import DOCUMENTS_LIBRARY_ID

    if await received_files.raw_now(DOCUMENTS_LIBRARY_ID, _rel_of(target)):
        raise HTTPException(status_code=409, detail={"code": "received_item", "message": RECEIVED_NOT_OPENED})


def _unique_path(dirpath: Path, name: str) -> Path:
    """A non-colliding path inside ``dirpath`` for ``name`` — appends
    `` (1)``, `` (2)`` … to the stem if the target already exists, so a
    second upload of "notes.txt" doesn't clobber the first."""
    target = dirpath / name
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    i = 1
    while True:
        cand = dirpath / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
        i += 1


def _ensure_parent_dir(target: Path) -> None:
    """Give a save somewhere to land WITHOUT letting it invent a folder
    tree inside the operator's Documents.

    ``documents_dir`` itself is still created on demand: a fresh install
    has no ``~/Documents`` until the first save, and refusing that save
    would leave the library permanently unreachable. Anything deeper has
    to exist already — which is exactly the rule ``POST /api/files/upload``
    follows on this same directory ("destination directory not found",
    404). The save routes used to call ``mkdir(parents=True)``, so a
    device-tier ``PUT /text/a/b/c.txt`` conjured ``a/b`` out of nothing,
    and ``PUT /sheet`` did it even for a save it was about to refuse.
    """
    base = _documents_dir()
    base.mkdir(parents=True, exist_ok=True)
    parent = target.parent
    if not parent.is_dir():
        try:
            shown = parent.relative_to(base).as_posix()
        except ValueError:                       # pragma: no cover — _safe_target
            shown = parent.name                  # already guarantees containment
        raise HTTPException(
            status_code=404, detail=f"{shown}: no such folder in Documents"
        )


@contextmanager
def _usable_path(rel: str):
    """Turn an OS-level complaint about a PATH into a 4xx instead of a 500.

    ``_safe_target`` refuses the shapes it can recognise, but the OS has
    limits this process cannot enumerate — a name past MAX_PATH, a reserved
    device name, a volume that disagrees — and every one of them arrives as
    an ``OSError`` or a ``ValueError`` out of ``stat()``, ``read_bytes()`` or
    ``write_text()``. Escaping the handler, that is a 500 in the log for an
    input any paired phone can send, and 500s that are really 400s are how
    real 500s go unnoticed. Nothing is written in any of these cases; only
    the status code and the log line change.

    ``HTTPException`` passes straight through: the refusals inside this block
    are answers, not accidents.
    """
    try:
        yield
    except HTTPException:
        raise
    except (OSError, ValueError) as e:
        raise HTTPException(
            status_code=400,
            detail=f"{rel}: not a usable document path ({type(e).__name__})",
        ) from None


# ─── What each editor is allowed to save ────────────────────────────
# ``_doc_category`` already answers "which editor opens this?" for the
# LIST view. The save routes ask it the mirror question — "did the editor
# that is saving actually open this?" — and refuse when the answer is no.
# One table, so an extension can never be openable by one editor and
# writable by another.
_TEXT_EDITOR_CATEGORIES = frozenset({"doc", "text"})


def is_document_name(name: str) -> bool:
    from web.backend.api.doc_types import is_document_name as check

    return check(name)


def documents_refusal(name: str) -> Optional[str]:
    from web.backend.api.doc_types import documents_refusal as why

    return why(name)


def _assert_saveable_name(target: Path) -> None:
    """Refuse a save whose FILENAME ``/api/files`` would refuse.

    ``POST /api/files/upload`` skips secret-shaped names
    (``.env``, ``*.key``, ``*.pem``, ``*.crt``, ``*.p12``, ``*.pfx``,
    ``pairing_token``, ``setup-code.txt``, …) before writing them, and
    every ``/api/files`` listing, download and zip then pretends such a
    file does not exist. A name this router will happily write but that
    router will never show again is a file hidden from the Files page in
    the library the Files page owns, so both doors call the same
    :func:`~web.backend.api.files_security.is_sensitive_name`.
    """
    if is_sensitive_name(target.name):
        raise HTTPException(
            status_code=400,
            detail=f"{target.name}: that name is reserved and is never saved here",
        )
    # And a type the Files page's Documents view would never list (it would
    # show in Other, where nothing opens it): doc_types.py.
    refusal = documents_refusal(target.name)
    if refusal:
        raise HTTPException(status_code=415, detail=f"{target.name}: {refusal}")


def _assert_text_editor_may_write(target: Path) -> None:
    """Refuse a ``PUT /text`` at a target the text editor could not open —
    BEFORE anything is created or overwritten.

    The save routes are device tier now, ``documents_dir`` defaults to the
    operator's real ``~/Documents``, and one household token is shared by
    every paired client. Without this check ``PUT /text`` is a
    general-purpose overwrite primitive: ``{"text": ""}`` at
    ``tax-return-2025.pdf`` truncates the PDF, at 200, with no delete verb
    and no admin anywhere in the request. Deleting is the one thing that
    stayed admin, so a save that can destroy an arbitrary file is the
    decision inverted, not implemented.

    Two questions, both answered from the file the caller named:

    * does the extension belong to THIS editor? ``_doc_category`` routes
      ``.xlsx``/``.csv`` to the sheet editor, ``.excalidraw`` to the
      whiteboard, ``.docx``/``.odt``/``.rtf``/``.xls``/``.ods`` to
      download-only and PDFs/images to a new tab — none of those are the
      text editor's to write;
    * if the file already exists, would :func:`read_text_file` have
      handed it over? It answers 415 for anything above
      ``_TEXT_MAX_BYTES`` or that is not valid UTF-8, which is what
      catches the binaries that wear an unrecognized extension
      (``backup.dat``, a ``.zip``, a keyfile with no suffix at all).

    The legitimate editor loses nothing: it only ever PUTs back a buffer
    it just GET'd from ``/text``, and ``/text`` already refused
    everything refused here. Creating a NEW file is untouched as long as
    the name is one the editor could open afterwards.
    """
    ext = target.suffix.lower()
    if ext in _FORMATTED_EXTS or ext == ".docx":
        # A formatted document is written only through PUT /doc, which
        # sanitises it; raw text here would skip that. A .docx is not text.
        raise HTTPException(
            status_code=415,
            detail=f"{ext} is saved by the document editor, not the text editor",
        )
    if _doc_category(ext) not in _TEXT_EDITOR_CATEGORIES:
        raise HTTPException(
            status_code=415,
            detail=(
                f"{ext or target.name} isn't editable in the text editor"
                " — open it with the editor that owns it"
            ),
        )
    if not target.exists():
        return
    if not target.is_file():
        raise HTTPException(
            status_code=415, detail=f"{_rel_of(target)} is a folder, not a document"
        )
    st = target.stat()
    if st.st_size > _TEXT_MAX_BYTES:
        raise HTTPException(
            status_code=415,
            detail=(
                f"{target.name} is {st.st_size} bytes — larger than the"
                f" {_TEXT_MAX_BYTES}-byte limit the text editor opens"
            ),
        )
    try:
        target.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=415,
            detail=(
                f"{target.name} isn't a text file — the text editor will not"
                " overwrite it"
            ),
        ) from None


def _assert_sheet_editor_may_write(target: Path) -> None:
    """Refuse a ``PUT /sheet`` at a non-sheet target BEFORE any directory
    is created or any byte written.

    ``_write_sheet_grid`` already raises this 415, but it raised it AFTER
    ``write_sheet`` had run ``mkdir(parents=True)``, so a refused request
    still left new folders behind. Asking first means a save the server
    will not do changes nothing at all.
    """
    ext = target.suffix.lower()
    if ext not in _EDITABLE_SHEET_EXTS:
        raise HTTPException(
            status_code=415,
            detail=f"{ext or target.name} isn't editable in the sheet editor (xlsx/csv only)",
        )


def _listing_changed() -> None:
    """A write landed in the Documents folder: the Files page's cached
    listing of it (listing_cache) is dropped, so the next page shows the new
    size and time even when the save rewrote a file in place — which moves
    no folder mtime."""
    listing_cache.invalidate("core:documents")


async def _assert_files_policy(request: Request, device_id: Optional[str]) -> None:
    """Run :mod:`web.backend.api.files`'s write policy for
    ``core:documents`` — the per-device block, the admin-write library
    list and the library's ``editable`` flag.

    ``/api/files`` and this router are two doors into one folder; see
    :func:`web.backend.api.files.assert_documents_write_allowed` for what
    it checks and for the one rule the doors still do not share.

    Imported inside the call because ``files`` imports THIS module at
    import time (for the extension tables), so the dependency can only
    run one way at module level. By call time both modules are loaded,
    and the late attribute lookup is also what lets a test stub the
    block on ``files`` and have it bite here too — proving the doors
    really share the check rather than each holding a copy.
    """
    from web.backend.api import files as files_api

    await files_api.assert_documents_write_allowed(request, device_id)


async def _collab_saved(request: Request, target: Path) -> None:
    """Tell co-editing (web/backend/api/collab.py) that a save landed. A save
    from a co-editing client carries ``X-Domovoi-Collab`` and is recorded as
    the clean file of its revision; any other save means the file changed
    under the shared state, which is then rebuilt from it. Never raises.
    For a route that cannot wrap its write in :func:`_collab_saving`;
    prefer that, which also refuses stale co-editing saves (imported late:
    collab imports this module)."""
    from web.backend.api import collab

    await collab.note_file_saved(request, target)


def _collab_saving(request: Request, target: Path):
    """``async with _collab_saving(request, target): <write the file>``.
    Wrap the WRITE of every save route for a co-edited type in it: a
    co-editing save that is older than what the file already holds, or from
    before the document was rebuilt or moved, is refused 409 before anything
    is written, and the path stays locked across the write and the note of
    what was written (so the outside-change check never mistakes it for
    someone else's). Imported late: collab imports this module."""
    from web.backend.api import collab

    return collab.saving(request, target)


async def _collab_forget(rel_paths: list[str]) -> None:
    """Deleted documents take their co-editing state and history with them."""
    from web.backend.api import collab

    await collab.forget_paths(rel_paths)


# ─── Schemas ────────────────────────────────────────────────────────
class DocumentRow(BaseModel):
    rel_path: str
    name: str
    ext: str
    size: int
    modified_at: float          # epoch seconds
    # Kept for API compatibility (the engine-lock concept is retired —
    # the homegrown editors are last-write-wins like the text editor).
    locked_by: Optional[str] = None
    # How the Documents page opens this file — see ``_doc_category``.
    category: str = "text"


class CreateRequest(BaseModel):
    name: str
    # "text" is the free-form kind: the name is taken VERBATIM — no
    # extension is forced. The others get their default ext appended.
    kind: Literal["doc", "sheet", "drawing", "text"]
    # Optional here, required on /api/files — see
    # files.assert_documents_write_allowed for why, and for what the
    # difference costs. When present, the same per-device block applies.
    device_id: Optional[str] = Field(None, min_length=3, max_length=64)


class DrawingReadRequest(BaseModel):
    rel_path: str


class DrawingWriteRequest(BaseModel):
    rel_path: str
    content: str
    fmt: Literal["excalidraw", "svg"] = "excalidraw"
    device_id: Optional[str] = Field(None, min_length=3, max_length=64)


class TextWriteRequest(BaseModel):
    text: str
    device_id: Optional[str] = Field(None, min_length=3, max_length=64)


class SheetCell(BaseModel):
    v: Optional[str] = None     # display/stored value
    f: Optional[str] = None     # formula string ("=SUM(A1:A3)") when present


class SheetWriteRequest(BaseModel):
    rows: list[list[Optional[SheetCell]]] = Field(..., max_length=_SHEET_MAX_ROWS)
    device_id: Optional[str] = Field(None, min_length=3, max_length=64)


class UploadResult(BaseModel):
    saved: list[str]
    skipped: list[str]


class DeleteRequest(BaseModel):
    rel_paths: list[str] = Field(..., min_length=1, max_length=1000)


class DeleteResult(BaseModel):
    deleted: list[str]
    failed: list[str]


class ZipRequest(BaseModel):
    rel_paths: list[str] = Field(..., min_length=1, max_length=500)


# ─── List ───────────────────────────────────────────────────────────
@router.get("", response_model=list[DocumentRow], dependencies=DAILY)
@router.get("/", response_model=list[DocumentRow], dependencies=DAILY)
async def list_documents(
    kind: Literal["all", "doc", "sheet", "drawing"] = Query("all"),
) -> list[DocumentRow]:
    """List files in the flat ``documents_dir`` filtered by extension for
    the requested view, each tagged with the ``category`` that tells the
    UI how to open it."""
    base = _documents_dir()
    exts = _KIND_EXTS.get(kind)
    rows: list[DocumentRow] = []
    if not base.exists():
        return rows

    for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        # The Files door's read filter (WEB-14): a secret-shaped name is
        # never listed — not by this door, not by that one.
        if is_sensitive_name(entry.name):
            continue
        # Only documents: the rest of this folder is the Files page's Other
        # (doc_types.py), and nothing here reads it.
        if not is_document_name(entry.name):
            continue
        ext = entry.suffix.lower()
        if kind == "all":
            pass
        elif kind == "doc":
            if ext in _NON_DOC_EXTS:
                continue
        elif ext not in exts:
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        rows.append(
            DocumentRow(
                rel_path=entry.name,
                name=entry.stem,
                ext=ext,
                size=st.st_size,
                modified_at=st.st_mtime,
                category=_doc_category(ext),
            )
        )
    return rows


# ─── Create a blank file ────────────────────────────────────────────
def _blank_xlsx() -> bytes:
    """A valid empty .xlsx with one blank sheet (openpyxl)."""
    from openpyxl import Workbook

    wb = Workbook()
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _blank_content(ext: str, title: str = "") -> bytes:
    if ext == ".xlsx":
        return _blank_xlsx()
    if ext == ".excalidraw":
        return (
            '{"type":"excalidraw","version":2,"source":"domovoi",'
            '"elements":[],"appState":{},"files":{}}'
        ).encode("utf-8")
    if ext == ".svg":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"></svg>'
        ).encode("utf-8")
    if ext in _FORMATTED_EXTS:
        return richdoc.document_file("<p></p>", title).encode("utf-8")
    if ext == ".docx":
        from docx import Document

        buf = io.BytesIO()
        Document().save(buf)
        return buf.getvalue()
    # .md / .txt / .csv — empty file is valid.
    return b""


# Default extension a "New <kind>" gets. A new document is a formatted
# document (.html, the live editor's own format); naming it "x.md" still
# makes a markdown one.
_KIND_NEW_EXT = {
    "doc": ".html",
    "sheet": ".xlsx",
    "drawing": ".excalidraw",
}


@router.post("/create", response_model=DocumentRow, dependencies=DEVICE)
async def create_document(request: Request, req: CreateRequest) -> DocumentRow:
    """Create a new blank file for a view. Name is a bare filename (any
    directory component is stripped). For doc/sheet/drawing the kind's
    default extension is appended when the user didn't type a recognized
    one; the ``text`` kind takes the name VERBATIM.

    Device tier, and held to the same write policy ``/api/files``
    applies to this library — see the module docstring's "two doors"."""
    await _assert_files_policy(request, req.device_id)
    raw = os.path.basename(req.name.replace("\\", "/")).strip()
    if not raw:
        raise HTTPException(status_code=400, detail="empty file name")
    ext = Path(raw).suffix.lower()
    if req.kind != "text" and ext not in _KIND_EXTS[req.kind]:
        ext = _KIND_NEW_EXT[req.kind]
        raw = f"{raw}{ext}"
    elif req.kind == "text" and not ext and not is_sensitive_name(raw):
        # A text file named "shopping" would be Other, which never opens
        # it: it is made as plain text. (Any other non-document name is
        # refused below, a reserved one as reserved.)
        ext = ".txt"
        raw = f"{raw}{ext}"
    target = _safe_target(raw)
    _assert_saveable_name(target)
    with _usable_path(raw):
        if target.exists():
            raise HTTPException(status_code=409, detail=f"{raw} already exists")
        _ensure_parent_dir(target)
        target.write_bytes(_blank_content(ext, target.stem))
        st = target.stat()
    _listing_changed()
    return DocumentRow(
        rel_path=target.name,
        name=target.stem,
        ext=ext,
        size=st.st_size,
        modified_at=st.st_mtime,
        category=_doc_category(ext),
    )


# ─── Delete (one or many) ───────────────────────────────────────────
@router.post("/delete", response_model=DeleteResult, dependencies=ADMIN)
async def delete_documents(req: DeleteRequest) -> DeleteResult:
    """Delete one or more files from ``documents_dir``. Best-effort per
    file — a bad/missing path lands in ``failed`` rather than aborting
    the whole batch."""
    deleted: list[str] = []
    failed: list[str] = []
    for rp in req.rel_paths:
        try:
            target = _safe_target(rp)
        except HTTPException:
            failed.append(rp)
            continue
        try:
            if target.exists() and target.is_file():
                target.unlink()
                deleted.append(_rel_of(target))
            else:
                failed.append(rp)
        except OSError:
            failed.append(rp)
    if deleted:
        _listing_changed()
        await _collab_forget(deleted)
        from web.backend.api.files import _each, _marks
        from web.backend.api.files_security import DOCUMENTS_LIBRARY_ID

        await _marks(lambda s, rf: _each(rf.drop, s, [(DOCUMENTS_LIBRARY_ID, rel) for rel in deleted]))
    return DeleteResult(deleted=deleted, failed=failed)


# ─── Bulk download (zip) ────────────────────────────────────────────
#: The zip is sent from its temporary file this much at a time.
_ZIP_SEND_CHUNK = 1024 * 1024


def _send_file_chunks(f: Any) -> Any:
    """The open temporary zip from the start, a chunk at a time, closed
    (and so deleted) when done or when the caller goes away. A sync
    generator: Starlette runs it in a worker thread."""
    try:
        f.seek(0)
        while chunk := f.read(_ZIP_SEND_CHUNK):
            yield chunk
    finally:
        f.close()


@router.post("/download-zip", dependencies=ADMIN)
async def download_zip(req: ZipRequest) -> Response:
    """Zip the requested files and return the archive (multi-select
    download). Written to a temporary file, never held whole in memory
    (OPS-5), then sent from it with an explicit Content-Length; the file
    is deleted once sent (or if anything fails first). Every path is
    containment-checked; missing ones are skipped."""
    # Deleted on close by the OS (unlinked at once on POSIX, O_TEMPORARY on
    # Windows), so even a crash mid-request leaves nothing behind.
    tmp = tempfile.TemporaryFile(prefix="domovoi-zip-", suffix=".zip")
    added = 0
    used: set[str] = set()

    def _arcname(name: str) -> str:
        # two files can share a name from different folders: keep both
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        out, n = name, 1
        while out.lower() in used:
            n += 1
            out = f"{stem} ({n}).{ext}" if ext else f"{stem} ({n})"
        used.add(out.lower())
        return out

    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for rp in req.rel_paths:
                try:
                    target = _readable_target(rp)
                except HTTPException:
                    continue
                if target.exists() and target.is_file():
                    word = None
                    if (
                        target.suffix.lower() in _FORMATTED_EXTS
                        and target.stat().st_size <= _DOC_MAX_BYTES
                    ):
                        # A formatted document is a Word file to anyone who
                        # opens the zip, as with the single Download. One that
                        # can't be converted goes in as it is rather than
                        # failing the whole zip.
                        try:
                            word = await _word_copy(
                                richdoc.document_body(
                                    target.read_bytes().decode("utf-8", errors="replace")
                                ),
                                target.stem,
                            )
                        except HTTPException:
                            word = None
                    if word is not None:
                        z.writestr(_arcname(f"{target.stem}.docx"), word)
                    else:
                        # Read and deflated a block at a time into the file,
                        # off the event loop.
                        await asyncio.to_thread(z.write, target, _arcname(target.name))
                    added += 1
        if not added:
            raise HTTPException(status_code=404, detail="none of the requested files exist")
        size = tmp.seek(0, os.SEEK_END)
    except BaseException:
        tmp.close()
        raise
    return StreamingResponse(
        _send_file_chunks(tmp),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="documents.zip"',
            "Content-Length": str(size),
        },
        # Closed (deleted) here too if the body was never sent; closing
        # twice is harmless.
        background=BackgroundTask(tmp.close),
    )


# ─── In-app text editor (.txt / .md / unrecognized) ─────────────────
@router.get("/text/{rel_path:path}", dependencies=DAILY)
async def read_text_file(rel_path: str) -> Any:
    """Read a file as UTF-8 text for the in-app editors (text + markdown).
    Falls back gracefully instead of choking on non-text input: a file
    over ``_TEXT_MAX_BYTES`` or that isn't valid UTF-8 returns 415 with
    ``{editable:false, reason:"too_large"|"binary"}``."""
    target = _readable_target(rel_path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    # Testing r17: a received file's text came back with 200 here.
    await _not_received(target)
    st = target.stat()
    if st.st_size > _TEXT_MAX_BYTES:
        return JSONResponse(
            status_code=415,
            content={
                "editable": False,
                "reason": "too_large",
                "size": st.st_size,
                "max": _TEXT_MAX_BYTES,
            },
        )
    data = target.read_bytes()
    try:
        body = data.decode("utf-8")
    except UnicodeDecodeError:
        return JSONResponse(
            status_code=415, content={"editable": False, "reason": "binary"}
        )
    newline = "\r\n" if "\r\n" in body else "\n"
    return {
        "rel_path": _rel_of(target),
        "text": body,
        "newline": newline,
        "size": st.st_size,
    }


@router.put("/text/{rel_path:path}", response_model=DocumentRow, dependencies=DEVICE)
async def write_text_file(
    request: Request, rel_path: str, req: TextWriteRequest
) -> DocumentRow:
    """Write text back to a file as UTF-8. Containment-checked; newlines
    preserved verbatim.

    Refuses — with 415, and without touching the disk — any target the
    text editor could not have opened; see
    :func:`_assert_text_editor_may_write`, which is what keeps a
    household save from being an overwrite primitive over the
    operator's ``~/Documents``."""
    await _assert_files_policy(request, req.device_id)
    target = _safe_target(rel_path)
    await _not_received(target)  # never rewritten in place (Testing r17)
    _assert_saveable_name(target)
    with _usable_path(rel_path):
        _assert_text_editor_may_write(target)
        _ensure_parent_dir(target)
        async with _collab_saving(request, target):
            target.write_text(req.text, encoding="utf-8", newline="")
        st = target.stat()
    _listing_changed()
    ext = target.suffix.lower()
    return DocumentRow(
        rel_path=target.name,
        name=target.stem,
        ext=ext,
        size=st.st_size,
        modified_at=st.st_mtime,
        category=_doc_category(ext),
    )


# ─── Homegrown spreadsheet editor (.xlsx / .csv) ────────────────────
def _cell_model(val: Any) -> dict[str, Any]:
    """One stored cell value as the editor sees it: ``{v, f}``. The read
    and the save's "did this cell change?" test share it, so an unchanged
    date, boolean or number compares equal to what the editor got and is
    never rewritten as text."""
    if isinstance(val, str) and val.startswith("="):
        return {"v": None, "f": val}
    if val is None:
        return {"v": None, "f": None}
    return {"v": str(val), "f": None}


def _grid_model(cell: Optional[SheetCell]) -> dict[str, Any]:
    """An editor cell normalised to the same shape as :func:`_cell_model`."""
    if cell is None:
        return {"v": None, "f": None}
    if cell.f:
        return {"v": None, "f": cell.f}
    if cell.v is None or cell.v == "":
        return {"v": None, "f": None}
    return {"v": cell.v, "f": None}


def _stored_value(model: dict[str, Any]) -> Any:
    """What to put in an openpyxl cell for an editor cell: formulas as
    formulas, numbers as numbers (so exports and formulas work), text as
    text, blank as None (which keeps the cell's formatting)."""
    if model["f"]:
        return model["f"]
    v = model["v"]
    if v is None:
        return None
    try:
        num = float(v)
    except ValueError:
        return v
    if num != num or num in (float("inf"), float("-inf")):
        return v  # "nan"/"inf" typed as text stay text
    return int(num) if num.is_integer() else num


def _read_sheet_grid(target: Path) -> list[list[dict[str, Any]]]:
    """Parse a sheet file into the grid model the editor consumes:
    ``rows[r][c] = {v: str|None, f: str|None}``. Bounded to the
    ``_SHEET_MAX_*`` window (truncated, never errored). .xlsx reads the
    FIRST worksheet; formulas come back as ``f`` with no cached value
    (the client grid re-evaluates). Rows are ragged, as .csv rows always
    were: trailing empty cells are not sent (read-only openpyxl pads every
    row out to the column cap, which showed every .xlsx 60 columns wide)."""
    ext = target.suffix.lower()
    grid: list[list[dict[str, Any]]] = []
    if ext == ".csv":
        with target.open("rb") as fh:
            raw = fh.read(_SHEET_READ_MAX_CSV_BYTES + 1)
        cut = len(raw) > _SHEET_READ_MAX_CSV_BYTES
        if cut:  # the last line may be partial: it is left out
            raw = raw[: raw.rfind(b"\n", 0, _SHEET_READ_MAX_CSV_BYTES) + 1]
        text_ = raw.decode("utf-8-sig", errors="replace")
        for r, row in enumerate(csv.reader(io.StringIO(text_, newline=""))):
            if r >= _SHEET_MAX_ROWS:
                break
            grid.append(
                [{"v": cell, "f": None} for cell in row[:_SHEET_MAX_COLS]]
            )
        return grid
    if ext == ".xlsx":
        _assert_xlsx_fits(target)
        try:
            return sheet_runner.run("grid", target)
        except sheet_runner.SheetFailed as exc:
            raise HTTPException(
                status_code=415,
                detail=f"{target.name} could not be read as a workbook. Download it and "
                "open it in a spreadsheet app.",
            ) from exc
    raise HTTPException(
        status_code=415,
        detail=f"{ext} isn't editable in the sheet editor (xlsx/csv only)",
    )


# Parts of an .xlsx that openpyxl does not read, so a load-and-save would
# silently drop them: charts, pictures and shapes (DrawingML under
# xl/drawings/, but not the vmlDrawing that carries cell comments, which it
# keeps), embedded media, pivot tables, threaded comments, slicers and
# timelines, form controls, ActiveX, embedded objects and the data model.
# What openpyxl drops from INSIDE a sheet (sparklines, x14 validation and
# conditional formatting) it warns about on load:
# sheet_workbook.load_xlsx turns that warning into the same refusal.
_XLSX_UNKEPT_PREFIXES = (
    "xl/charts/", "xl/media/", "xl/pivotTables/", "xl/pivotCache/",
    "xl/threadedComments/", "xl/slicers/", "xl/slicerCaches/", "xl/timelines/",
    "xl/timelineCaches/", "xl/ctrlProps/", "xl/activeX/", "xl/embeddings/", "xl/model/",
    "xl/persons/",
)
_UNKEPT_SAVE = (
    "{name} has charts, pictures or pivot tables (or other parts, such as sparklines) "
    "the sheet editor can't keep, so it was not saved. Edit it in a spreadsheet app."
)


# What an .xlsx may hold once inflated before either sheet route opens it.
# openpyxl reads a workbook's parts into memory with no bound of its own:
# the save loads the whole workbook, and even the read-only read holds the
# shared strings and styles. The Documents door takes uploads far larger than
# any sheet, so without this a small archive that unpacks to gigabytes was a
# one-request memory exhaustion for anything with a device token. The zip
# directory states the sizes up front, so nothing is inflated to find out.
_XLSX_MAX_INFLATED_BYTES = 256 * 1024 * 1024


def _zipfile_opens(target: Path) -> bool:
    """Whether ``zipfile`` (so openpyxl) can open ``target``. Asked after the
    precheck refused it: a forged end record can fail that and still open, and
    ``zipfile.is_zipfile`` answers differently from one Python to the next."""
    try:
        with zipfile.ZipFile(target):
            return True
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
        return False


def _assert_xlsx_fits(target: Path) -> None:
    """413 when ``target``'s zip directory says its entries unpack to more
    than ``_XLSX_MAX_INFLATED_BYTES`` in all; 422 when a part can't be read
    in bounded memory or holds more than the directory says
    (``safe.check_for_library``: openpyxl reads parts whole). A file that
    is not a zip is left for the caller, which refuses it in its own words."""
    try:
        safe.precheck_zip(target, "workbook")
        with zipfile.ZipFile(target) as z:
            total = sum(info.file_size for info in z.infolist())
    except safe.TooManyParts as e:
        raise HTTPException(status_code=413, detail=f"{target.name} can't be opened here. {e}") from e
    except (zipfile.BadZipFile, OSError):
        return
    except safe.Refused as e:
        # Only a file openpyxl couldn't open either goes on unchecked.
        if not _zipfile_opens(target):
            return
        raise HTTPException(status_code=422, detail=f"{target.name} can't be opened here. {e}") from e
    if total > _XLSX_MAX_INFLATED_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"{target.name} is too large to open in the sheet editor: it unpacks "
            f"to more than {_XLSX_MAX_INFLATED_BYTES // (1024 * 1024)} MiB.",
        )
    try:
        # The zip alone here; the XML in it is read in the sheet worker.
        safe.check_for_library(target, "workbook", xml=False)
    except safe.Refused as e:
        raise HTTPException(status_code=422, detail=f"{target.name} can't be opened here. {e}") from e


# What an existing sheet may be for the editor to save into it. A save
# keeps everything the editor can't show, so it reads the WHOLE file
# first: openpyxl holds an .xlsx at about 16 times its inflated size and
# csv.reader a .csv at about 12 times its size on disk (2026-10-16 delta
# review S6: 643 MB for a 2.4 MB workbook, 1.6 GB for a 101 MB CSV, on the
# web's event loop). Past these a save is refused with 413 before anything
# is read, as the text editor refuses files past 2 MB; under them a save
# takes at most ~280 MB and ~5 s, in the one-thread "sheets" pool, so
# saves never run on the event loop and never two at once.
_SHEET_SAVE_MAX_INFLATED_BYTES = 16 * 1024 * 1024
_SHEET_SAVE_MAX_CSV_BYTES = 8 * 1024 * 1024
_MIB = 1024 * 1024


def _size_past_limit(size: int, limit: int) -> str:
    """``size`` in words for a refusal that also names ``limit``, never
    as the same number (F-053: "it is 8 MB, and the editor saves sheets up
    to 8 MB" for an 8.4 MB file). Whole megabytes when that already reads
    as more than the limit, else one decimal, else "just over"."""
    mib, cap = size / _MIB, limit / _MIB
    whole = f"{mib:.0f}"
    if float(whole) > cap:
        return f"{whole} MB"
    tenth = f"{mib:.1f}"
    if float(tenth) > cap:
        return f"{tenth} MB"
    return f"just over {cap:g} MB"


def _assert_sheet_save_fits(target: Path) -> None:
    """413 when the sheet already at ``target`` is too large to save into
    (above). A new file, or one that is no zip (the caller refuses that in
    its own words), passes."""
    try:
        if not target.is_file():
            return
        if target.suffix.lower() == ".csv":
            size = target.stat().st_size
            limit = _SHEET_SAVE_MAX_CSV_BYTES
            what = "is"
        else:
            safe.precheck_zip(target, "workbook")
            with zipfile.ZipFile(target) as z:
                size = sum(info.file_size for info in z.infolist())
            limit = _SHEET_SAVE_MAX_INFLATED_BYTES
            what = "unpacks to"
    except safe.TooManyParts as e:
        raise HTTPException(status_code=413, detail=f"{target.name} can't be saved from the sheet editor. {e} Nothing was changed.") from e
    except (zipfile.BadZipFile, OSError):
        return
    except safe.Refused as e:
        if not _zipfile_opens(target):
            return
        raise HTTPException(status_code=422, detail=f"{target.name} can't be saved from the sheet editor. {e} Nothing was changed.") from e
    if size > limit:
        raise HTTPException(
            status_code=413,
            detail=f"{target.name} is too large to save from the sheet editor: it {what} "
            f"{_size_past_limit(size, limit)}, and the "
            f"editor saves sheets up to {limit // _MIB} MB. Nothing was changed. "
            "Edit it in a spreadsheet app.",
        )


def _xlsx_unkept_parts(target: Path) -> bool:
    try:
        safe.precheck_zip(target, "workbook")
        with zipfile.ZipFile(target) as z:
            names = z.namelist()
    except (zipfile.BadZipFile, OSError, safe.Refused):
        return False
    for n in names:
        if n.startswith(_XLSX_UNKEPT_PREFIXES):
            return True
        if n.startswith("xl/drawings/") and not n.startswith("xl/drawings/vmlDrawing") \
                and n.endswith(".xml"):
            return True
    return False


#: :func:`_replace_atomically` without a version to compare.
_UNCHECKED = "unchecked"


def _changed_meanwhile(target: Path, *, grid: bool) -> HTTPException:
    """409: somebody else wrote the file since this save began. The
    workbook editor offers to keep its copy (``reason: "changed"``); the
    grid editors show the sentence as it is. A file that is gone says so
    (``gone``): there is no other copy to open."""
    if _sheet_version(target) is None:
        if grid:
            return HTTPException(
                status_code=409,
                detail="That file was moved or deleted, so nothing was written. Saving again "
                "makes it anew here.",
            )
        return HTTPException(
            status_code=409,
            detail={
                "reason": "changed",
                "gone": True,
                "message": "That file was moved or deleted, so nothing was written.",
            },
        )
    if grid:
        return HTTPException(
            status_code=409,
            detail="Someone else changed this file, so it wasn't saved. Saving again "
            "replaces their change with your edits.",
        )
    return HTTPException(
        status_code=409,
        detail={
            "reason": "changed",
            "message": f"{target.name} was saved from another device after you "
            "opened it.",
        },
    )


#: A save's temporary file older than this belongs to a save that was
#: stopped (the sheet worker's time limit).
_STOPPED_SAVE_SEC = 90.0


def _sweep_stopped_saves(target: Path) -> None:
    """Removes what a save stopped by a restart left beside ``target``."""
    try:
        for left in target.parent.glob(f".{glob.escape(target.name)}.saving-*"):
            if time.time() - left.stat().st_mtime > _STOPPED_SAVE_SEC:
                left.unlink()
    except OSError:
        pass


_LOCKED_ERRNOS = frozenset({errno.EACCES, errno.EPERM, errno.EROFS, errno.EBUSY, errno.ETXTBSY})
_FULL_ERRNOS = frozenset({errno.ENOSPC, errno.EFBIG, getattr(errno, "EDQUOT", errno.ENOSPC)})


def _disk_answers(*, grid: bool) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """What the disk refused, said in words, for a save of ``target``.
    Anything else stays an ``OSError`` (a path the system won't take)."""
    def wrap(save: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(save)
        def answered(target: Path, *args: Any) -> Any:
            try:
                return save(target, *args)
            except OSError as e:
                kept = " Nothing was changed, and your edits are still open."
                if e.errno in _LOCKED_ERRNOS:
                    raise HTTPException(
                        status_code=423,
                        detail="That file is open in another program or is read-only." + kept,
                    ) from e
                if e.errno in _FULL_ERRNOS:
                    raise HTTPException(status_code=507, detail="The disk is full." + kept) from e
                if e.errno == errno.ENOENT and not target.exists():
                    raise _changed_meanwhile(target, grid=grid) from e
                raise

        return answered

    return wrap


def _replace_atomically(
    target: Path, write: Callable[[Path], None], *, expect: Optional[str] = _UNCHECKED,
    report: Optional[Callable[[Path, str], None]] = None, grid: bool = True,
) -> Optional[str]:
    """Write through a temporary file beside ``target`` and swap it in, so
    a save that fails half way never leaves a truncated spreadsheet.

    Returns the version of what it wrote (not of what is there afterwards).

    ``expect`` is the version (:func:`_sheet_version`, None for no file) the
    save began from: if the file has another one just before the swap, it
    is left as it is (409). ``report`` is told the finished temporary file
    and its version before the swap, which keeps both."""
    _sweep_stopped_saves(target)
    tmp = target.with_name(f".{target.name}.saving-{os.getpid()}")
    try:
        write(tmp)
        if tmp.exists():
            with open(tmp, "r+b") as fh:
                os.fsync(fh.fileno())  # on the disk before it takes the name
        written = _sheet_version(tmp)
        if report is not None:
            report(tmp, written)
        try:
            if expect != _UNCHECKED and _sheet_version(target) != expect:
                raise _changed_meanwhile(target, grid=grid)
            os.replace(tmp, target)
        except BaseException:
            if report is not None:
                report(None, None)  # not swapped in: forget the note
            raise
        return written
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _write_csv_grid(
    target: Path,
    rows: list[list[Optional[SheetCell]]],
    max_rows: int = _SHEET_MAX_ROWS,
    max_cols: int = _SHEET_MAX_COLS,
    *,
    grid: bool = True,
    expect: Optional[str] = _UNCHECKED,
) -> Optional[str]:
    """Write the grid as CSV. The editor only ever saw the first
    ``max_rows`` x ``max_cols``; anything the file holds beyond that
    window is carried over as it was rather than dropped, and a UTF-8
    byte-order mark the file started with is kept."""
    original: list[list[str]] = []
    bom = False
    # The caller's own look at the file, when it had one: the older wins.
    seen = _sheet_version(target) if expect == _UNCHECKED else expect
    _assert_sheet_save_fits(target)
    if target.is_file():
        raw = target.read_bytes()
        bom = raw.startswith(codecs.BOM_UTF8)
        original = list(csv.reader(io.StringIO(raw.decode("utf-8-sig", errors="replace"), newline="")))

    def text(c: Optional[SheetCell]) -> str:
        return c.f if c and c.f else (c.v if c and c.v is not None else "")

    window = max_rows if len(original) > max_rows else len(rows)
    out: list[list[str]] = []
    for r in range(window):
        part = [text(c) for c in rows[r][:max_cols]] if r < len(rows) else []
        beyond = original[r][max_cols:] if r < len(original) else []
        if beyond:
            part = part + [""] * (max_cols - len(part)) + beyond
        out.append(part)
    out.extend(original[max_rows:])

    def write(path: Path) -> None:
        with path.open("w", encoding="utf-8-sig" if bom else "utf-8", newline="") as fh:
            csv.writer(fh).writerows(out)

    return _replace_atomically(target, write, expect=seen, grid=grid)


def _xlsx_grid(target: Path) -> list[list[dict[str, Any]]]:
    """The first sheet of the workbook as the grid model. Runs in the sheet
    worker (:mod:`web.backend.sheet_worker`): openpyxl builds objects far
    larger than the file."""
    from openpyxl import load_workbook

    grid: list[list[dict[str, Any]]] = []
    wb = load_workbook(target, data_only=False, read_only=True)
    try:
        ws = wb.worksheets[0]
        for row in ws.iter_rows(max_row=_SHEET_MAX_ROWS, max_col=_SHEET_MAX_COLS):
            cells = [_cell_model(cell.value) for cell in row]
            while cells and cells[-1]["v"] is None and cells[-1]["f"] is None:
                cells.pop()
            grid.append(cells)
    finally:
        wb.close()
    # Trim fully-empty trailing rows read_only mode can over-report.
    while grid and not grid[-1]:
        grid.pop()
    return grid


def _write_xlsx_grid(target: Path, rows: list[list[Optional[SheetCell]]]) -> None:
    """Save the grid into the workbook that is already there: only cells
    whose value changed are touched, inside the editor's window of the
    first sheet, so formatting, column widths, merges, other sheets and
    everything past the window survive. (This used to build a brand-new
    workbook, which threw all of that away.) A new file starts blank."""
    seen = _sheet_version(target)  # before anything is read: see _replace_atomically
    if target.is_file() and target.stat().st_size > 0:
        _assert_xlsx_fits(target)
        _assert_sheet_save_fits(target)
        if _xlsx_unkept_parts(target):
            raise HTTPException(status_code=409, detail=_UNKEPT_SAVE.format(name=target.name))
        sheet_runner.run("save_grid", target, expect=seen,
                         rows=[[c.model_dump() if c else None for c in r] for r in rows])
        return
    _apply_grid(target, rows, load=False, expect=seen)  # a new name, or an empty file


def _unreadable(target: Path) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=f"{target.name} could not be read as a workbook, so it was not "
        "saved. Open it in a spreadsheet app.",
    )


def _load_to_save(target: Path) -> Any:
    """The workbook on disk, to save into; 409 when it can't be, or when
    a load-and-save would lose something. Runs in the sheet worker."""
    try:
        wb, lost = sheet_workbook.load_xlsx(target)
    except MemoryError:
        raise
    except OSError as exc:
        if exc.errno is not None:  # the disk's refusal (locked, gone): see _disk_answers
            raise
        raise _unreadable(target) from exc  # openpyxl's own "no workbook in it"
    except Exception as exc:  # noqa: BLE001 — whatever openpyxl could not read
        # Not a workbook this server can open (an .xls renamed, a damaged
        # file). The old save would have put a brand-new workbook in its
        # place; refusing keeps a file nobody could inspect from being
        # replaced by a grid that was never read from it.
        raise _unreadable(target) from exc
    if lost:
        raise HTTPException(status_code=409, detail=_UNKEPT_SAVE.format(name=target.name))
    return wb


def _apply_grid(
    target: Path, rows: list[list[Optional[SheetCell]]], *, load: bool = True,
    expect: Optional[str] = _UNCHECKED, report: Optional[Callable[[Path, str], None]] = None,
) -> None:
    from openpyxl import Workbook
    from openpyxl.cell.cell import MergedCell

    wb = _load_to_save(target) if load else Workbook()
    ws = wb.worksheets[0]

    # The window the editor saw is authoritative: a cell it left blank is
    # cleared (value only, its formatting stays), a cell outside it is not
    # looked at. ws._cells is read directly so that walking the window does
    # not create a cell object for every empty position.
    height = min(_SHEET_MAX_ROWS, max(len(rows), ws.max_row or 0))
    width = min(_SHEET_MAX_COLS, max([len(r) for r in rows] + [ws.max_column or 0]))
    for r in range(1, height + 1):
        grid_row = rows[r - 1] if r - 1 < len(rows) else []
        for c in range(1, width + 1):
            want = _grid_model(grid_row[c - 1] if c - 1 < len(grid_row) else None)
            existing = ws._cells.get((r, c))
            have = _cell_model(existing.value if existing is not None else None)
            if want == have:
                continue
            if isinstance(existing, MergedCell):
                continue  # covered by a merge; only its top-left cell holds a value
            ws.cell(row=r, column=c).value = _stored_value(want)

    _replace_atomically(target, lambda path: wb.save(path), expect=expect, report=report)


@_disk_answers(grid=True)
def _write_sheet_grid(target: Path, rows: list[list[Optional[SheetCell]]]) -> None:
    ext = target.suffix.lower()
    if ext == ".csv":
        _write_csv_grid(target, rows)
        return
    if ext == ".xlsx":
        _write_xlsx_grid(target, rows)
        return
    raise HTTPException(
        status_code=415,
        detail=f"{ext} isn't editable in the sheet editor (xlsx/csv only)",
    )


@router.get("/sheet/{rel_path:path}", dependencies=DAILY)
async def read_sheet(request: Request, rel_path: str) -> dict[str, Any]:
    """The grid model for the homegrown sheet editor. 415 for sheet types
    it can't round-trip (.xls/.ods → the UI offers download instead)."""
    target = _readable_target(rel_path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    await _not_received(target)
    async with sheet_queue.turn(request, wait=sheet_queue.WAIT_SEC):
        rows = await executors.run("sheets", _read_sheet_grid, target)
    return {
        "rel_path": _rel_of(target),
        "rows": rows,
        "max_rows": _SHEET_MAX_ROWS,
        "max_cols": _SHEET_MAX_COLS,
    }


@router.put("/sheet/{rel_path:path}", response_model=DocumentRow, dependencies=DEVICE)
async def write_sheet(
    request: Request, rel_path: str, req: SheetWriteRequest
) -> DocumentRow:
    """Write the editor grid back: .csv gets values (formula strings kept
    verbatim as text), .xlsx gets formulas as formulas and numbers as
    numbers (openpyxl). An existing file is updated in place, cell by
    changed cell, so what the editor cannot show (formatting, other
    sheets, anything past its window) survives; an .xlsx holding charts,
    pictures or pivot tables is refused with 409 rather than stripped.
    A non-sheet target is refused with 415 up front, so a save the server
    will not do leaves nothing behind. An existing sheet too large to save
    into is refused with 413 before it is read (delta review S6); the save
    runs in the one-thread ``sheets`` pool, never on the event loop."""
    await _assert_files_policy(request, req.device_id)
    target = _safe_target(rel_path)
    await _not_received(target)  # never rewritten in place (Testing r17)
    _assert_saveable_name(target)
    _assert_sheet_editor_may_write(target)
    if any(len(row) > _SHEET_MAX_COLS for row in req.rows):
        raise HTTPException(status_code=413, detail=f"more than {_SHEET_MAX_COLS} columns")
    with _usable_path(rel_path):
        _ensure_parent_dir(target)
        async with sheet_queue.turn(request, req.device_id, wait=sheet_queue.WAIT_SEC), \
                _collab_saving(request, target):
            await executors.run("sheets", _write_sheet_grid, target, req.rows)
        st = target.stat()
    _listing_changed()
    ext = target.suffix.lower()
    return DocumentRow(
        rel_path=target.name, name=target.stem, ext=ext,
        size=st.st_size, modified_at=st.st_mtime,
        category=_doc_category(ext),
    )


# ─── Univer sheet editor: the whole workbook (.xlsx / .csv) ─────────
# web/static/sheet_editor.jsx (Univer, open-source core) reads and saves
# the workbook model in sheet_workbook.py. The /sheet grid routes above
# stay for the phone app's own grid editor and older clients.
_WB_CSV_ROWS = sheet_workbook.WINDOW_ROWS
_WB_CSV_COLS = sheet_workbook.WINDOW_COLS


def _sheet_version(target: Path) -> Optional[str]:
    """What a save compares against to tell "nobody else saved": the
    file's modification time (ns) and size; None for no file."""
    try:
        st = target.stat()
    except OSError:
        return None
    return f"{st.st_mtime_ns}-{st.st_size}"


def _blank_workbook(name: str) -> dict[str, Any]:
    return {
        "workbook": {
            "id": "domovoi-sheet", "name": name, "appVersion": "domovoi", "locale": "enUS",
            "styles": {}, "sheetOrder": ["s0"],
            "sheets": {"s0": {"id": "s0", "name": "Sheet1", "rowCount": 1000, "columnCount": 26,
                              "cellData": {}}},
        },
        "truncated": [],
    }


_TOO_MANY_CELLS = (
    "{name} is too big to edit here (more than {n:,} filled cells), so it opens "
    "read-only and only part of it is shown. Edit it in a spreadsheet app."
)


def _read_workbook_model(target: Path) -> dict[str, Any]:
    """The editor's view of a sheet file, and whether it may save it."""
    ext = target.suffix.lower()
    if ext == ".csv":
        model = sheet_workbook.read_csv(target, _WB_CSV_ROWS, _WB_CSV_COLS)
        model.update(format="csv", editable=True, why=None)
        try:
            _assert_sheet_save_fits(target)
        except HTTPException as exc:
            model.update(editable=False, why=str(exc.detail))
        if model.pop("over_budget", False) and model["editable"]:
            model.update(editable=False, why=_TOO_MANY_CELLS.format(
                name=target.name, n=sheet_workbook.MAX_OPEN_CELLS))
        return model
    if ext != ".xlsx":
        raise HTTPException(
            status_code=415,
            detail=f"{ext} isn't editable in the sheet editor (xlsx/csv only)",
        )
    if target.stat().st_size == 0:
        model = _blank_workbook(target.stem)
        model.update(format="xlsx", editable=True, why=None)
        return model
    _assert_xlsx_fits(target)
    try:
        _assert_sheet_save_fits(target)
        too_big = None
    except HTTPException as exc:
        too_big = str(exc.detail)
    try:
        model = sheet_runner.run("values" if too_big else "workbook", target)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — whatever openpyxl could not read
        raise HTTPException(
            status_code=415,
            detail=f"{target.name} could not be read as a workbook. Download it and "
            "open it in a spreadsheet app.",
        ) from exc
    why = too_big
    if why is None and model.pop("over_budget", False):
        why = _TOO_MANY_CELLS.format(name=target.name, n=sheet_workbook.MAX_OPEN_CELLS)
    if why is None and (_xlsx_unkept_parts(target) or model.get("lost")):
        why = (f"{target.name} has charts, pictures or pivot tables (or other parts, such as "
               "sparklines) the sheet editor can't keep, so it opens read-only here. Edit it "
               "in a spreadsheet app.")
    model.pop("over_budget", None)
    model.pop("lost", None)
    if why is None:
        why = _unsaveable_why(target, model["workbook"])
    model.update(format="xlsx", editable=why is None, why=why)
    return model


def _unsaveable_why(target: Path, workbook: dict[str, Any]) -> Optional[str]:
    """A file that opens editable must be one its own unchanged snapshot can
    be saved from: run the save's checks on it (merges past the limits, a
    sheet name or text a save refuses, ...) and, if they fail, say so and
    open it read-only, rather than let someone edit what can't be saved."""
    snap = dict(workbook)
    snap["sheets"] = {sid: dict(sh, origin=sid) for sid, sh in (workbook.get("sheets") or {}).items()}
    try:
        sheet_workbook.validate_snapshot(snap)
    except sheet_workbook.WorkbookRefused as exc:
        return (f"{target.name} can't be saved from the sheet editor ({exc.detail}), so it "
                "opens read-only here. Edit it in a spreadsheet app.")
    return None


def _read_workbook_json(target: Path, rel: str) -> bytes:
    """The whole GET answer, built AND serialised in the sheets pool, so a
    big workbook never costs the event loop its JSON encoding."""
    import json as _json

    version = _sheet_version(target)
    model = _read_workbook_model(target)
    body = {
        "rel_path": rel,
        "version": version,
        "window": {"rows": sheet_workbook.WINDOW_ROWS, "cols": sheet_workbook.WINDOW_COLS},
        **model,
    }
    # Not escaped: \uXXXX would make non-Latin text several times as long.
    return _json.dumps(body, separators=(",", ":"), allow_nan=False, ensure_ascii=False).encode(
        "utf-8", "replace")


def _parse_workbook_put(raw: bytes) -> dict[str, Any]:
    """The PUT body, parsed and checked in the sheets pool (a big body is
    seconds of json work that must not run on the event loop)."""
    import json as _json

    try:
        body = _json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(status_code=400, detail="the body is not valid JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="the body must be an object")
    base = body.get("base_version")
    if base is not None and (not isinstance(base, str) or len(base) > 64):
        raise HTTPException(status_code=400, detail="base_version must be text")
    force = body.get("force", False)
    if not isinstance(force, bool):
        raise HTTPException(status_code=400, detail="force must be true or false")
    device = body.get("device_id")
    if device is not None and (not isinstance(device, str) or not 3 <= len(device) <= 64):
        raise HTTPException(status_code=400, detail="device_id is not a device id")
    sheet_workbook.validate_snapshot(body.get("workbook"))
    return {"workbook": body["workbook"], "base_version": base, "force": force, "device_id": device}


@_disk_answers(grid=False)
def _write_workbook_file(
    target: Path, snapshot: dict[str, Any], base_version: Optional[str], force: bool,
) -> Optional[str]:
    """Save ``snapshot`` into ``target`` (in the one-thread sheets pool, so
    the version check and the write can't interleave with another save).
    Returns the new version."""
    sheet_workbook.validate_snapshot(snapshot)  # before anything touches openpyxl
    seen = _sheet_version(target)  # before anything is read: see _replace_atomically
    if not force and seen != base_version:
        raise _changed_meanwhile(target, grid=False)
    ext = target.suffix.lower()
    if ext == ".csv":
        rows = sheet_workbook.csv_rows(snapshot)
        grid = [[SheetCell(v=t) if t != "" else None for t in row] for row in rows]
        return _write_csv_grid(target, grid, _WB_CSV_ROWS, _WB_CSV_COLS, grid=False, expect=seen)
    if ext != ".xlsx":  # pragma: no cover — _assert_sheet_editor_may_write ran first
        raise HTTPException(status_code=415, detail=f"{ext} isn't editable in the sheet editor")
    if target.is_file() and target.stat().st_size > 0:
        _assert_xlsx_fits(target)
        _assert_sheet_save_fits(target)
        if _xlsx_unkept_parts(target):
            raise HTTPException(status_code=409, detail=_UNKEPT_SAVE.format(name=target.name))
        # The version of what was written, not of whatever is there now.
        return sheet_runner.run("save_workbook", target, expect=seen, snapshot=snapshot)
    return _apply_snapshot(target, snapshot, load=False, expect=seen)


def _apply_snapshot(
    target: Path, snapshot: Any, *, load: bool = True,
    expect: Optional[str] = _UNCHECKED, report: Optional[Callable[[Path, str], None]] = None,
) -> Optional[str]:
    from openpyxl import Workbook

    wb = _load_to_save(target) if load else Workbook()
    sheet_workbook.write_xlsx(wb, snapshot)
    return _replace_atomically(target, lambda path: wb.save(path), expect=expect, report=report, grid=False)


@router.get("/workbook/{rel_path:path}", dependencies=DAILY)
async def read_workbook(request: Request, rel_path: str) -> Response:
    """The whole workbook for the Univer sheet editor (every sheet, values,
    formulas, formatting, merges, sizes, frozen panes), its ``version`` for
    the save's stale check, and whether it may be saved here
    (``editable``/``why``). At most ``MAX_OPEN_CELLS`` cells in all; a
    bigger workbook opens read-only. 415 for types it can't open."""
    target = _readable_target(rel_path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    await _not_received(target)
    with _usable_path(rel_path):
        async with sheet_queue.turn(request):
            body = await executors.run("sheets", _read_workbook_json, target, _rel_of(target))
    return Response(content=body, media_type="application/json")


@router.put("/workbook/{rel_path:path}", dependencies=DEVICE)
async def write_workbook(request: Request, rel_path: str) -> dict[str, Any]:
    """Save the editor's workbook into the file in place: only what changed
    is written, so what the editor doesn't show survives (see
    sheet_workbook). Body ``{workbook, base_version, force?, device_id?}``,
    parsed and checked off the event loop before openpyxl sees it (400 for
    a malformed snapshot, 413 past the size limits). 409 ``{reason:
    "changed"}`` when someone else saved since ``base_version`` (send
    ``force`` to overwrite), 409 for files with parts openpyxl can't keep
    and for a rename that would break references, 415 for non-sheet
    targets."""
    target = _safe_target(rel_path)
    await _not_received(target)  # never rewritten in place (Testing r17)
    _assert_saveable_name(target)
    _assert_sheet_editor_may_write(target)
    # The body first, then the turn: an upload that stalls must not hold one.
    # The parse still waits for it (it runs in the same one-thread pool).
    async with sheet_queue.upload(request) as raw:
        async with sheet_queue.turn(request, sheet_queue.body_device_id(raw)):
            req = await executors.run("sheets", _parse_workbook_put, raw)
            await _assert_files_policy(request, req["device_id"])
            with _usable_path(rel_path):
                _ensure_parent_dir(target)
                version = await executors.run(
                    "sheets", _write_workbook_file, target, req["workbook"], req["base_version"],
                    req["force"],
                )
            st = target.stat()
        _listing_changed()
        ext = target.suffix.lower()
    return {
        "rel_path": _rel_of(target), "name": target.stem, "ext": ext,
        "size": st.st_size, "modified_at": st.st_mtime,
        "category": _doc_category(ext), "version": version,
    }


# Who else has a sheet open, so the editor can say "Kitchen tablet has this
# sheet open too" instead of letting two people overwrite each other
# unawares. In memory, per web process: it is a courtesy, not a lock (the
# save's version check is what actually stops a silent overwrite). Only
# files that exist are tracked, a bounded number of them, and the device is
# the one the REQUEST identifies (X-Device-Id, the registration cookie;
# files.caller_device_id), never a name the body asks for.
_PRESENCE_TTL = 40.0
_PRESENCE_MAX_PATHS = 500
_PRESENCE_MAX_SESSIONS = 20
_presence: dict[str, dict[str, tuple[Optional[str], float]]] = {}


class PresenceRequest(BaseModel):
    session_id: str = Field(..., min_length=8, max_length=64)
    leaving: bool = False


async def _device_names(device_ids: list[str]) -> dict[str, str]:
    if not device_ids:
        return {}
    try:
        from sqlalchemy import bindparam, text as sql_text
        from web.backend.db import session_scope

        async with session_scope() as s:
            rows = (await s.execute(
                sql_text("SELECT device_id, name FROM devices WHERE device_id IN :ids")
                .bindparams(bindparam("ids", expanding=True)),
                {"ids": device_ids},
            )).all()
        return {r[0]: r[1] for r in rows if r[1]}
    except Exception:  # noqa: BLE001 — names are a nicety; never fail the ping
        log.debug("presence: device names unavailable", exc_info=True)
        return {}


@router.post("/presence/{rel_path:path}", dependencies=DEVICE)
async def sheet_presence(request: Request, rel_path: str, req: PresenceRequest) -> dict[str, Any]:
    """Heartbeat from an open sheet editor (every ~15 s; ``leaving`` on
    close). Answers who ELSE has the same file open, by device name. 404
    for a file that isn't there (or isn't readable here); 429 when too
    many sheets or sessions are open to track."""
    import time

    from web.backend.api.files import caller_device_id

    target = _readable_target(rel_path)
    if not target.is_file() or target.suffix.lower() not in _SHEET_EXTS:
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    key = _rel_of(target)
    now = time.monotonic()
    for k in list(_presence):
        live = {sid: v for sid, v in _presence[k].items() if now - v[1] < _PRESENCE_TTL}
        if live:
            _presence[k] = live
        else:
            del _presence[k]
    here = _presence.get(key)
    if req.leaving:
        if here is not None:
            here.pop(req.session_id, None)
    else:
        if here is None:
            if len(_presence) >= _PRESENCE_MAX_PATHS:
                raise HTTPException(status_code=429, detail="too many sheets open to track")
            here = _presence[key] = {}
        if req.session_id not in here and len(here) >= _PRESENCE_MAX_SESSIONS:
            raise HTTPException(status_code=429, detail="too many editors on this sheet")
        here[req.session_id] = (caller_device_id(request, None), now)
    if here is None:
        return {"others": []}
    me = caller_device_id(request, None)
    others = [dev for sid, (dev, _) in here.items() if sid != req.session_id and (dev is None or dev != me)]
    names = await _device_names(sorted({d for d in others if d}))
    if not here:
        _presence.pop(key, None)
    # One name per device: a page reloaded leaves its old session to time out.
    return {"others": sorted({names.get(d or "", "another device") for d in others})}


# ─── Exports (docx from markdown · csv/xlsx from sheets) ────────────
#: The most lines a Markdown or text file may have to be made into Word:
#: building the copy costs more per line the longer it gets.
DOCX_MAX_LINES = 20_000


def assert_docx_lines(text_: str) -> None:
    """Refuse (``413``) a text past :data:`DOCX_MAX_LINES` lines before any
    Word copy of it is built. Lines as the builder splits them: ``\r``,
    U+2028 and the other line breaks count, not only ``\n``."""
    if len(text_.splitlines()) >= DOCX_MAX_LINES:
        raise HTTPException(
            status_code=413,
            detail=f"that is more than {DOCX_MAX_LINES:,} lines, too long to make into Word",
        )


@router.get("/export/doc/{rel_path:path}", dependencies=MEDIA)
async def export_doc(rel_path: str, fmt: Literal["docx"] = Query("docx")) -> Response:
    """Export a markdown/text document as .docx (attachment). ``.doc`` is
    a legacy binary format nothing open writes reliably — Word opens
    .docx everywhere the user asked for .doc."""
    target = _readable_target(rel_path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    await _not_received(target)
    ext = target.suffix.lower()
    if ext not in (_MARKDOWN_EXTS | _FORMATTED_EXTS | {".txt"}):
        raise HTTPException(status_code=415, detail="docx export is for documents (.html/.md/.txt)")
    if target.stat().st_size > _DOC_MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"{target.name} is too large to export")
    text_ = target.read_bytes().decode("utf-8", errors="replace")
    if ext in _FORMATTED_EXTS:
        data = await _word_copy(richdoc.document_body(text_), target.stem)
    else:
        assert_docx_lines(text_)
        data = await _word_copy(text_, target.stem, kind="markdown")
    return Response(
        content=data,
        media_type=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
        headers={**_download_headers(target.stem, ".docx"), "Content-Length": str(len(data))},
    )


def _download_headers(stem: str, ext: str) -> dict[str, str]:
    """``Content-Disposition`` for a file named after a document: an ASCII
    fallback with no quote or control character in it, and the real name
    (any alphabet) in ``filename*`` (security audit round 6, DOC-14: a
    Cyrillic name was a 500, a quote in a name added a parameter)."""
    from urllib.parse import quote

    from web.backend.api.audio_serve import safe_download_name

    name = safe_download_name(stem, fallback="Document") + ext
    fallback = _ASCII_NAME_UNSAFE.sub("_", name)
    return {"Content-Disposition": f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"}


#: What the ASCII fallback name may hold; anything else becomes "_".
_ASCII_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9 ._()-]")


@router.get("/export/sheet/{rel_path:path}", dependencies=MEDIA)
async def export_sheet(
    request: Request, rel_path: str, fmt: Literal["csv", "xlsx"] = Query("csv")
) -> Response:
    """Export a sheet as .csv or .xlsx (attachment), converting through
    the same grid model the editor uses."""
    target = _readable_target(rel_path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    await _not_received(target)
    async with sheet_queue.turn(request, wait=sheet_queue.WAIT_SEC):
        data, media, name = await executors.run("sheets", _sheet_export_bytes, target, fmt)
    return Response(
        content=data,
        media_type=media,
        headers={**_download_headers(target.stem, "." + name.rsplit(".", 1)[-1]),
                 "Content-Length": str(len(data))},
    )


def _sheet_export_bytes(target: Path, fmt: str) -> tuple[bytes, str, str]:
    """The export's file, read and built in the sheets pool, never on the
    event loop."""
    grid = _read_sheet_grid(target)  # 415s for non-editable types

    if fmt == "csv":
        out = io.StringIO()
        w = csv.writer(out)
        for row in grid:
            w.writerow([(c["f"] or c["v"] or "") for c in row])
        data = out.getvalue().encode("utf-8")
        media = "text/csv"
        name = f"{target.stem}.csv"
    else:
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        for r, row in enumerate(grid, start=1):
            for c, cell in enumerate(row, start=1):
                val = cell["f"] if cell["f"] else cell["v"]
                if val is None or val == "":
                    continue
                if not cell["f"]:
                    try:
                        num = float(val)
                        val = int(num) if num.is_integer() else num
                    except ValueError:
                        pass
                ws.cell(row=r, column=c, value=val)
        buf = io.BytesIO()
        wb.save(buf)
        data = buf.getvalue()
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        name = f"{target.stem}.xlsx"
    return data, media, name


# ─── The live document editor (.html / .md / .docx) ─────────────────
# web/static/doc_editor.jsx (window.DomovoiDocEditor) opens three kinds of
# file and saves each as itself:
#
#   * a formatted document (.html/.htm): the editor's content, sanitised
#     HERE on every load and every save (domovoi.richdoc.sanitize_html),
#     written as one self-contained page (richdoc.document_file);
#   * markdown (.md): the editor sends its markdown serialisation;
#   * Word (.docx): read in the browser (mammoth, from /raw); a save the
#     person chose to keep as Word is converted here (richdoc.word).
#
# The co-editing saver (wf/doc-collab) writes the clean file through the
# same PUT, so a document saved by one person or by five is the same file.

#: The largest formatted document (pictures embedded) or markdown file the
#: editor opens or saves. Pictures are downscaled to about 2000 px and
#: compressed before they are embedded, so this is a lot of them.
_DOC_MAX_BYTES = 32 * 1024 * 1024
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _editor_format(ext: str) -> str:
    ext = ext.lower()
    if ext in _FORMATTED_EXTS:
        return "html"
    if ext in _MARKDOWN_EXTS:
        return "md"
    if ext == ".docx":
        return "docx"
    raise HTTPException(
        status_code=415, detail=f"{ext or 'that file'} isn't opened by the document editor"
    )


class DocWriteRequest(BaseModel):
    # The editor's content (body only, no page wrapper) for .html/.docx.
    html: Optional[str] = Field(None, max_length=_DOC_MAX_BYTES)
    # The editor's markdown, required for a .md target.
    markdown: Optional[str] = Field(None, max_length=_DOC_MAX_BYTES)
    device_id: Optional[str] = Field(None, min_length=3, max_length=64)
    # An empty document may replace a file that says something only when the
    # editor says the emptiness is real (the person deleted everything, or
    # restored an empty version) and not a passing state (an editor that has
    # not loaded yet, or is closing). See _assert_not_blanking.
    allow_empty: bool = False


# Elements that are content even with no text in them.
_CONTENT_TAGS = re.compile(r"<\s*(img|figure|table|hr|video|audio|svg|object|embed|iframe)\b", re.I)


def _strip_tags(html: str) -> str:
    """``html`` with each tag replaced by a space: exactly
    ``re.sub(r"<[^>]*>", " ", html)``, in one pass. The pattern is
    quadratic: from every "<" it reads on to the next ">", so 32 MB of "<"
    with no ">" (what a save may carry) held the web process for hours
    (CodeQL py/polynomial-redos, 2026-11)."""
    out: list[str] = []
    done = 0
    while (start := html.find("<", done)) >= 0:
        end = html.find(">", start + 1)
        if end < 0:
            break  # no ">" after this "<", so none after any later one
        out.append(html[done:start])
        out.append(" ")
        done = end + 1
    out.append(html[done:])
    return "".join(out)


def _blank_html(html: str) -> bool:
    """True when an editor body shows nothing: no text, no picture, table or
    rule (one empty paragraph, a few line breaks)."""
    import html as htmllib

    if _CONTENT_TAGS.search(html or ""):
        return False
    text = htmllib.unescape(_strip_tags(html or ""))
    return not text.replace("\u00a0", " ").replace("\u200b", "").strip()


def _file_says_something(target: Path, fmt: str) -> bool:
    """Whether the file on disk has content worth protecting (unreadable or
    missing: nothing to protect)."""
    try:
        if not target.is_file():
            return False
        if target.stat().st_size > _DOC_MAX_BYTES * 2:
            return True
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if fmt == "md":
        return bool(text.strip())
    return not _blank_html(richdoc.document_body(text))


def _assert_not_blanking(target: Path, fmt: str, req: "DocWriteRequest") -> None:
    """The last line of defence against an editor in a passing state (not
    loaded yet, closing, a stale copy) writing an EMPTY document over a file
    that says something: refused 409 unless the request carries
    ``allow_empty`` (the editor sends it only for an emptiness the person
    made). Word files are not checked (never co-edited; the Word choice is
    an explicit save)."""
    if req.allow_empty or fmt == "docx":
        return
    blank = (not (req.markdown or "").strip()) if fmt == "md" else _blank_html(req.html or "")
    if blank and _file_says_something(target, fmt):
        raise HTTPException(status_code=409, detail={
            "reason": "empty_over_content",
            "message": "Not saved: this would have replaced the document with an empty one.",
        })


class DocSaveAsRequest(DocWriteRequest):
    # The document being saved under another format; the new file goes
    # beside it, named after it, never over an existing file.
    from_path: str = Field(..., min_length=1, max_length=1024)
    format: Literal["html", "docx", "md"]


class DocConvertRequest(BaseModel):
    html: str = Field(..., max_length=_DOC_MAX_BYTES)
    title: str = Field("", max_length=200)


async def _word_copy(markup: str, title: str, *, kind: str = "html") -> bytes:
    """``markup`` (HTML, or Markdown/text with ``kind="markdown"``) as Word,
    converted (HTML sanitised) in its own capped, time-limited process
    (domovoi.richdoc.runner): a hostile document costs that one conversion,
    never the web process or its documents pool."""
    from domovoi.richdoc import runner

    try:
        return await runner.to_docx(markup, title, kind=kind)
    except runner.ConvertFailed as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


async def _doc_bytes(fmt: str, html_: Optional[str], markdown: Optional[str], title: str) -> bytes:
    """What a save writes for ``fmt``, built from the request: never on the
    event loop (the allowlist pass in the ``documents`` pool, Word in its
    own process)."""
    if fmt == "md":
        if markdown is None:
            raise HTTPException(status_code=422, detail="a markdown save needs `markdown`")
        return markdown.encode("utf-8")
    if html_ is None:
        raise HTTPException(status_code=422, detail="this save needs `html`")
    if fmt == "docx":
        return await _word_copy(html_, title)
    body = await executors.run("documents", richdoc.sanitize_html, html_)
    data = richdoc.document_file(body, title).encode("utf-8")
    if len(data) > _DOC_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"that document is larger than {_DOC_MAX_BYTES // _MIB} MB; "
            "try smaller or fewer pictures",
        )
    return data


def _assert_doc_overwritable(target: Path, fmt: str) -> None:
    """Refuse a save over a file the editor could not have opened: the
    mirror of :func:`_assert_text_editor_may_write` for this editor, so a
    save is never an overwrite of something it never read."""
    if not target.exists():
        return
    if not target.is_file():
        raise HTTPException(status_code=415, detail=f"{_rel_of(target)} is a folder, not a document")
    if target.stat().st_size > _DOC_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"{target.name} is larger than the {_DOC_MAX_BYTES // _MIB} MB the editor opens",
        )
    if fmt == "md":
        try:
            target.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(
                status_code=415, detail=f"{target.name} isn't a text file; it was not overwritten"
            ) from None
    elif fmt == "docx" and not zipfile.is_zipfile(target):
        raise HTTPException(
            status_code=409, detail=f"{target.name} isn't a Word file; it was not overwritten"
        )


def _row(target: Path) -> DocumentRow:
    st = target.stat()
    ext = target.suffix.lower()
    return DocumentRow(
        rel_path=_rel_of(target), name=target.stem, ext=ext, size=st.st_size,
        modified_at=st.st_mtime, category=_doc_category(ext),
    )


def _read_doc(target: Path, fmt: str) -> dict[str, Any]:
    data = target.read_bytes()
    if fmt == "html":
        text_ = data.decode("utf-8", errors="replace")
        return {"html": richdoc.sanitize_html(richdoc.document_body(text_))}
    try:
        return {"markdown": data.decode("utf-8-sig")}
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail=f"{target.name} isn't a text file") from None


@router.get("/doc/{rel_path:path}", dependencies=DAILY)
async def read_doc(rel_path: str) -> dict[str, Any]:
    """A document for the editor: a formatted document's content, already
    sanitised and without its page wrapper (``html``); a markdown file's
    text (``markdown``); for a .docx, only its details (the browser reads
    ``/raw`` and converts it)."""
    target = _readable_target(rel_path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    await _not_received(target)
    fmt = _editor_format(target.suffix)
    with _usable_path(rel_path):
        st = target.stat()
        if st.st_size > _DOC_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"{target.name} is larger than the {_DOC_MAX_BYTES // _MIB} MB the editor opens",
            )
        out: dict[str, Any] = {
            "rel_path": _rel_of(target), "name": target.stem, "ext": target.suffix.lower(),
            "format": fmt, "size": st.st_size, "modified_at": st.st_mtime,
        }
        if fmt != "docx":
            out.update(await executors.run("documents", _read_doc, target, fmt))
    return out


@router.put("/doc/{rel_path:path}", response_model=DocumentRow, dependencies=DEVICE)
async def write_doc(request: Request, rel_path: str, req: DocWriteRequest) -> DocumentRow:
    """Save the editor's document as the file it is (see the section
    comment): .html sanitised and wrapped, .md as the editor's markdown,
    .docx converted. Device tier and the Files write policy, like every
    other save here; written through a temporary file, so a failed save
    never leaves half a document."""
    await _assert_files_policy(request, req.device_id)
    target = _safe_target(rel_path)
    await _not_received(target)  # never rewritten in place (Testing r17)
    _assert_saveable_name(target)
    fmt = _editor_format(target.suffix)
    with _usable_path(rel_path):
        _assert_doc_overwritable(target, fmt)
        _ensure_parent_dir(target)
        data = await _doc_bytes(fmt, req.html, req.markdown, target.stem)
        _assert_not_blanking(target, fmt, req)
        # Co-editing (wf/doc-collab) refuses a stale co-editing save here,
        # 409 before anything is written, and notes what was written.
        async with _collab_saving(request, target):
            _replace_atomically(target, lambda p: p.write_bytes(data))
        row = _row(target)
    _listing_changed()
    return row


@router.post("/doc-save-as", response_model=DocumentRow, dependencies=DEVICE)
async def save_doc_as(request: Request, req: DocSaveAsRequest) -> DocumentRow:
    """"Save as formatted document" (from a .md or a .docx) and "save as
    Word": a NEW file beside ``from_path``, named after it, with `` (1)``
    and so on when that name is taken. Nothing existing is overwritten."""
    await _assert_files_policy(request, req.device_id)
    source = _safe_target(req.from_path)
    await _not_received(source)
    ext = {"html": ".html", "docx": ".docx", "md": ".md"}[req.format]
    with _usable_path(req.from_path):
        _ensure_parent_dir(source)
        target = _unique_path(source.parent, f"{source.stem}{ext}")
        target = _safe_target(_rel_of(target.resolve(strict=False)))
        _assert_saveable_name(target)
        data = await _doc_bytes(req.format, req.html, req.markdown, target.stem)
        # Exclusive create: a file that appeared since _unique_path looked
        # is left alone, and this save is refused rather than written over it.
        async with _collab_saving(request, target):
            try:
                with open(target, "xb") as fh:
                    fh.write(data)
            except FileExistsError:
                raise HTTPException(status_code=409, detail=f"{target.name} already exists") from None
        row = _row(target)
    _listing_changed()
    return row


@router.post("/convert/docx", dependencies=DAILY)
async def convert_to_docx(req: DocConvertRequest) -> Response:
    """The editor's content as a Word file, for "Download as Word": what is
    on screen, saved or not. Nothing is written on the server."""
    from web.backend.api.audio_serve import attachment_headers, safe_download_name

    data = await _word_copy(req.html, req.title)
    name = safe_download_name(req.title, fallback="Document")
    return Response(
        content=data, media_type=_DOCX,
        headers={**attachment_headers(f"{name}.docx"), "Content-Length": str(len(data))},
    )


# ─── Upload files into documents_dir ────────────────────────────────
@router.post(
    "/upload",
    response_model=UploadResult,
    # Multipart, so the preflight-forcing header rides along (WEB-6).
    dependencies=[*DEVICE, Depends(require_requested_with)],
)
async def upload_documents(
    request: Request,
    files: list[UploadFile] = File(...),
    device_id: Optional[str] = Form(None, min_length=3, max_length=64),
    folder: Optional[Literal["From Chat"]] = Form(
        None, description='Where in Documents: the top (default), or "From Chat" (made when missing), where '
                          "the app's Send to home puts a phone chat's document"),
) -> UploadResult:
    """Upload one or more files straight into ``documents_dir`` from the
    browser. Filenames are sanitized to a bare basename (defanging
    ``../`` / zip-slip traversal across both separators), then deduped —
    and secret-shaped names are skipped exactly as
    ``POST /api/files/upload`` skips them, so the two doors into this
    one folder cannot be played off against each other.

    ``folder="From Chat"`` puts the files in Documents → From Chat (the
    one folder a client may name here; it is made when missing, as a scan
    makes Scans), where home-server chats save their drafts."""
    await _assert_files_policy(request, device_id)
    top = _documents_dir()
    try:
        top.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise HTTPException(
            status_code=500, detail=os_error_detail("couldn't make the documents folder", e)
        ) from e
    base = top
    if folder:
        sub = top / folder
        if sub.is_symlink():
            raise HTTPException(status_code=409, detail=f"Documents/{folder} is a link; nothing is written through it")
        sub.mkdir(exist_ok=True)
        base = sub.resolve()
        try:
            base.relative_to(top)
        except ValueError:
            raise HTTPException(status_code=409, detail=f"Documents/{folder} leads outside Documents") from None

    saved: list[str] = []
    skipped: list[str] = []
    wrong_type = 0

    for up in files:
        raw = up.filename or "upload"
        name = os.path.basename(raw.replace("\\", "/")).strip()
        if not name or name in (".", ".."):
            skipped.append(f"{raw!r}: bad filename")
            continue
        # The same filter, from the same module, that
        # POST /api/files/upload applies to this very directory: a name
        # that door refuses must not land through this one, or the Files
        # page ends up owning a library holding a file it will never
        # list, serve or include in an export.
        if is_sensitive_name(name):
            skipped.append(f"{name}: that name is reserved and is never saved here")
            continue
        # The upload door does not go through _safe_target (it basenames its
        # input instead), so it asks the same question here: a name this
        # filesystem would store under a DIFFERENT name, or not at all.
        unstorable = unstorable_reason(name)
        if unstorable is not None:
            skipped.append(f"{name}: {unstorable}")
            continue
        # Documents only (doc_types.py): the rest goes in through Other.
        refusal = documents_refusal(name)
        if refusal:
            skipped.append(f"{name}: {refusal}")
            wrong_type += 1
            continue
        data = await up.read()
        target = _unique_path(base, name)
        try:
            target.resolve(strict=False).relative_to(base)
        except ValueError:
            skipped.append(f"{name}: refused (escapes documents_dir)")
            continue
        try:
            target.write_bytes(data)
        except OSError as e:
            skipped.append(f"{name}: write failed ({e})")
            continue
        saved.append(target.relative_to(top).as_posix() if folder else target.name)

    if saved:
        _listing_changed()
    if not saved and wrong_type and wrong_type == len(skipped):
        raise HTTPException(status_code=415, detail="; ".join(skipped))
    if not saved:
        raise HTTPException(
            status_code=400,
            detail="no files saved" + (f"; {skipped}" if skipped else ""),
        )
    return UploadResult(saved=saved, skipped=skipped)


# ─── Browser-facing raw serve (PDFs / images / open-raw fallback) ───
@router.get("/raw/{rel_path:path}", dependencies=MEDIA)
async def serve_raw(rel_path: str) -> FileResponse:
    """Serve a file's bytes to the BROWSER (plain ``window.open`` works)
    with the right ``Content-Type``. PDFs and pictures render inline —
    that is what the New-tab affordance is for — but a document that the
    browser would treat as CODE comes back as a download instead, under
    the headers in :mod:`web.backend.api.inline_serve`. A ``.html`` or
    ``.svg`` saved in this folder is a document, not a page of the
    dashboard, and must never run on the dashboard's origin.

    Read scope is bounded entirely by the containment check."""
    target = _readable_target(rel_path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"{rel_path} not found")
    mime, _ = mimetypes.guess_type(target.name)
    media_type = mime or "application/octet-stream"
    return FileResponse(
        str(target),
        media_type=media_type,
        filename=target.name,
        content_disposition_type=disposition_for(media_type, target.name),
        headers=inert_headers(media_type, target.name),
    )


# ─── Excalidraw (in-page, no lock) ──────────────────────────────────
@router.post("/drawings/read", dependencies=[Depends(require_device)])
async def read_drawing(req: DrawingReadRequest) -> dict[str, str]:
    """Load an Excalidraw scene (.excalidraw JSON) or .svg for editing."""
    target = _readable_target(req.rel_path)
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"{req.rel_path} not found")
    if target.suffix.lower() not in _DRAWING_EXTS:
        raise HTTPException(status_code=400, detail="not a drawing file")
    await _not_received(target)
    return {
        "rel_path": _rel_of(target),
        "content": target.read_text(encoding="utf-8"),
    }


@router.post("/drawings/write", dependencies=DEVICE)
async def write_drawing(request: Request, req: DrawingWriteRequest) -> DocumentRow:
    """Save an Excalidraw scene / exported SVG into ``documents_dir``."""
    await _assert_files_policy(request, req.device_id)
    target = _safe_target(req.rel_path)
    await _not_received(target)  # never rewritten in place (Testing r17)
    if target.suffix.lower() not in _DRAWING_EXTS:
        raise HTTPException(
            status_code=400, detail="drawing must be .excalidraw or .svg"
        )
    _assert_saveable_name(target)
    with _usable_path(req.rel_path):
        _ensure_parent_dir(target)
        target.write_text(req.content, encoding="utf-8")
        st = target.stat()
    _listing_changed()
    return DocumentRow(
        rel_path=target.name,
        name=target.stem,
        ext=target.suffix.lower(),
        size=st.st_size,
        modified_at=st.st_mtime,
    )
