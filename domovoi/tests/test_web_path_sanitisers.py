"""The web's path checks on user-named files: realpath, then a prefix test
on the folder plus its separator (the form CodeQL's py/path-injection reads
as a sanitiser). Each site refuses a ``..`` name and a file inside the
folder that is a link pointing out of it, and returns the resolved path for
an ordinary file.

* ``web/backend/api/audiobooks.py`` ``_safe_within`` (a book's file or a
  folder book's chapter, under AUDIOBOOKS_DIR)
* ``web/backend/api/wake_words.py`` ``_guarded_raw_clip`` (one recorded
  clip, under the wake word's clip folder)
* ``web/backend/api/voices.py`` ``_voice_file`` (an uploaded Piper voice's
  files, under the voice-models folder)
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import HTTPException

from web.backend.api import audiobooks, voices, wake_words


def _link_out(link: Path, target: Path) -> None:
    """A link at ``link`` to ``target``; skipped where the platform won't
    make one (Windows without the symlink privilege)."""
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"no symlinks here: {e}")


@pytest.fixture
def tree(tmp_path: Path) -> tuple[Path, Path]:
    inside = tmp_path / "inside"
    inside.mkdir()
    secret = tmp_path / "outside.secret"
    secret.write_bytes(b"not yours")
    return inside, secret


# ── audiobooks ───────────────────────────────────────────────────────────

@pytest.fixture
def books(tree, monkeypatch) -> tuple[Path, Path]:
    inside, secret = tree
    monkeypatch.setattr(audiobooks.core_settings, "audiobooks_dir", str(inside))
    return inside, secret


def test_audiobooks_serves_a_file_inside(books) -> None:
    inside, _ = books
    (inside / "book.mp3").write_bytes(b"x")
    assert audiobooks._safe_within(inside / "book.mp3") == Path(os.path.realpath(inside / "book.mp3"))


def test_audiobooks_refuses_a_traversal(books) -> None:
    inside, _ = books
    with pytest.raises(HTTPException) as e:
        audiobooks._safe_within(inside / ".." / "outside.secret")
    assert e.value.status_code == 400
    assert str(inside) not in e.value.detail          # never the server's path


def test_audiobooks_refuses_a_link_pointing_out(books) -> None:
    inside, secret = books
    _link_out(inside / "chapter.mp3", secret)
    with pytest.raises(HTTPException) as e:
        audiobooks._safe_within(inside / "chapter.mp3")
    assert e.value.status_code == 400


def test_audiobooks_a_missing_file_inside_is_404(books) -> None:
    inside, _ = books
    with pytest.raises(HTTPException) as e:
        audiobooks._safe_within(inside / "gone.mp3")
    assert e.value.status_code == 404


# ── wake-word clips ──────────────────────────────────────────────────────

def test_a_clip_inside_is_returned_resolved(tree) -> None:
    inside, _ = tree
    (inside / "take_001.wav").write_bytes(b"x")
    got = wake_words._guarded_raw_clip(inside, "take_001.wav")
    assert got == Path(os.path.realpath(inside / "take_001.wav"))


@pytest.mark.parametrize("name", ["../outside.secret", "..", "sub/../../outside.secret"])
def test_a_clip_name_that_climbs_out_is_refused(tree, name) -> None:
    inside, _ = tree
    with pytest.raises(HTTPException) as e:
        wake_words._guarded_raw_clip(inside, name)
    assert e.value.status_code == 400


def test_a_clip_that_is_a_link_pointing_out_is_refused(tree) -> None:
    inside, secret = tree
    _link_out(inside / "take_002.wav", secret)
    with pytest.raises(HTTPException) as e:
        wake_words._guarded_raw_clip(inside, "take_002.wav")
    assert e.value.status_code == 400


# ── uploaded voices ──────────────────────────────────────────────────────

def test_a_voice_file_inside_is_returned_resolved(tree) -> None:
    inside, _ = tree
    got = voices._voice_file(inside, "amy.onnx.part")
    assert got == Path(os.path.realpath(inside / "amy.onnx.part"))


def test_a_voice_file_name_that_climbs_out_is_refused(tree) -> None:
    inside, _ = tree
    with pytest.raises(HTTPException) as e:
        voices._voice_file(inside, "../outside.onnx")
    assert e.value.status_code == 400


def test_a_voice_file_that_is_a_link_pointing_out_is_refused(tree) -> None:
    inside, secret = tree
    _link_out(inside / "amy.onnx", secret)
    with pytest.raises(HTTPException) as e:
        voices._voice_file(inside, "amy.onnx")
    assert e.value.status_code == 400
