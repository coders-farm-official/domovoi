"""More of Testing's web board on main (2026-12-04, for 1.5.1).

* F-034: a document path that climbs out of the Documents folder
  ("..%2Fx" on /api/documents/raw) was refused with a message naming the
  server's absolute Documents path. It names neither the folder nor the
  path that was sent (R8-MAIN151-1); the log keeps both.
* The document editor's close logged React's "unmount a root while
  rendering": the overlay destroys its editor from an effect cleanup and
  the editor unmounted its own root right there. It is marked dead at once
  (a save that arrives then is still refused) and unmounted on the next
  tick.

(F-036, a renamed chat that didn't refresh other rails, is pinned in
test_chat_live_events.py.)
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
from fastapi import HTTPException

from web.backend.api import documents

REPO = Path(__file__).resolve().parents[2]


def test_a_path_out_of_documents_never_names_the_folder(monkeypatch, tmp_path, caplog) -> None:
    home = tmp_path / "private-home" / "Documents"
    home.mkdir(parents=True)
    monkeypatch.setattr(documents.core_settings, "documents_dir", str(home))
    with caplog.at_level(logging.WARNING, logger=documents.log.name):
        with pytest.raises(HTTPException) as e:
            documents._safe_target("../x")
    assert e.value.status_code == 400
    detail = str(e.value.detail)
    assert "Documents folder" in detail
    assert "../x" not in detail                           # not what was sent
    assert str(home) not in detail and "private-home" not in detail
    assert "private-home" in caplog.text                  # the log keeps it
    assert "'../x'" in caplog.text


def test_a_path_inside_documents_still_resolves(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(documents.core_settings, "documents_dir", str(tmp_path))
    assert documents._safe_target("notes/a.md") == (tmp_path / "notes" / "a.md").resolve()


def test_the_editor_unmounts_its_root_after_react_is_done() -> None:
    src = (REPO / "web" / "static" / "doc_editor.jsx").read_text(encoding="utf-8")
    m = re.search(r"destroy: \(\) => \{\n(.*?)\n      \},", src, re.S)
    assert m, "the editor's destroy() moved"
    body = m.group(1)
    assert "bridge.destroyed = true" in body
    assert body.index("bridge.destroyed = true") < body.index("setTimeout(")
    assert "root.unmount()" in body.split("setTimeout(", 1)[1]
    # Dead at once: a save arriving between destroy() and the unmount is refused.
    assert "isLive: () => !bridge.destroyed && " in src
