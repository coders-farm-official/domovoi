"""A house whose data folder MOVED is not a copy (DKR-9, domovoi/docker_names.py):
its identity file travels with it and keeps its salt, and its containers
from the old folder are made again for the new one, said as information,
never as a Health error. A real copy, or anything unclear, still is one."""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

import pytest

from domovoi import docker_names as dn
from domovoi.tests.conftest import requires_db

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"
SFX_A = "1a2b3c4d"


@pytest.fixture(autouse=True)
def _clean_identity():
    dn.reset_for_tests()
    yield
    dn.reset_for_tests()


def _house_file(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / dn.IDENTITY_FILE_NAME
    dn.set_for_tests(HOUSE_A)
    dn._set_home(f)
    dn.write_identity_file((), path=f)
    return f


def _move(tmp_path) -> tuple[Path, Path, tuple]:
    """home/.domovoi moved to home2/.domovoi: returns (old dir, new file, the
    old (salt, since, stamp))."""
    old = tmp_path / "home" / ".domovoi"
    _house_file(old)
    before =(dn._STATE.home_salt, dn._STATE.home_since, dn._STATE.home)
    new = tmp_path / "home2" / ".domovoi"
    shutil.copytree(old, new)
    shutil.rmtree(tmp_path / "home")
    return old, new / dn.IDENTITY_FILE_NAME, before


async def test_a_moved_folder_keeps_its_salt_and_says_so_as_information(tmp_path, caplog) -> None:
    old, g, (salt, since, stamp) = _move(tmp_path)
    dn.set_for_tests(HOUSE_A)
    state = await dn._old_folder_state(g)
    assert state == "gone"
    with caplog.at_level(logging.INFO, logger="domovoi.docker_names"):
        dn._set_home(g, old_folder=state)
    assert dn._STATE.home_salt == salt and dn._STATE.home_since == since
    assert dn._STATE.home != stamp                    # the folder is part of the stamp
    assert any("data folder moved from" in r.getMessage() and r.levelno == logging.INFO
               for r in caplog.records)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_a_copy_whose_original_is_still_there_gets_a_salt_of_its_own(tmp_path) -> None:
    old = tmp_path / "home" / ".domovoi"
    f = _house_file(old)
    salt = dn._STATE.home_salt
    new = tmp_path / "home-copy" / ".domovoi"
    new.mkdir(parents=True)
    (new / dn.IDENTITY_FILE_NAME).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    dn.set_for_tests(HOUSE_A)
    state = await dn._old_folder_state(new / dn.IDENTITY_FILE_NAME)
    assert state == "ours"
    dn._set_home(new / dn.IDENTITY_FILE_NAME, old_folder=state)
    assert dn._STATE.home_salt != salt


async def test_the_old_folders_containers_after_a_move_are_a_soft_line_until_remade(tmp_path, caplog,
                                                                              monkeypatch) -> None:
    old, g, (salt, since, stamp) = _move(tmp_path)
    dn.set_for_tests(HOUSE_A, required=True)
    dn._set_home(g, old_folder="gone")

    async def no(*a, **k):
        raise AssertionError("re-identified after a move")

    monkeypatch.setattr(dn, "reidentify", no)

    async def rows(sfx):
        return [(f"domovoi-mpd-kitchen-{SFX_A}", stamp, str(old), time.time() - 3600)]

    with caplog.at_level(logging.INFO, logger="domovoi.docker_names"):
        assert await dn.check_home_copy(list_stamped=rows) is False
    assert any("data folder moved from" in r.getMessage() for r in caplog.records)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    # A soft line on Health while the old folder's containers remain (a copy
    # whose original was renamed looks the same from here).
    note = dn.problem() or ""
    assert "data folder moved from" in note and "new identity" in note and "LINUX_HOST.md" in note
    assert await dn.recheck_move(list_stamped=rows) is True and dn.problem() == note

    async def remade(sfx):                            # the players made again: the new stamp
        return [(f"domovoi-mpd-kitchen-{SFX_A}", dn._STATE.home, dn._STATE.home_dir, time.time())]

    assert await dn.recheck_move(list_stamped=remade) is False
    assert dn.problem() is None


async def test_a_plain_move_with_no_old_containers_shows_nothing(tmp_path) -> None:
    old, g, _ = _move(tmp_path)
    dn.set_for_tests(HOUSE_A, required=True)
    dn._set_home(g, old_folder="gone")

    async def rows(sfx):
        return []

    assert await dn.check_home_copy(list_stamped=rows) is False
    assert dn.problem() is None and dn._STATE.move_note is None


@requires_db
async def test_the_new_identity_command_gives_this_house_its_own(db_session, tmp_path) -> None:
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    before = await dn.load(file=f)
    dn.reset_for_tests()
    after = await dn.new_identity_cli(file=f)
    assert after != before and dn.suffix() == after
    assert f"suffix {after}" in f.read_text(encoding="utf-8")


@pytest.mark.parametrize("case", ["old-folder-still-there", "not-our-stamp"])
async def test_anything_that_is_not_a_clean_move_stays_an_error(tmp_path, caplog, monkeypatch, case) -> None:
    old, g, (salt, since, stamp) = _move(tmp_path)
    dn.set_for_tests(HOUSE_A, required=True)
    dn._set_home(g, old_folder="gone")

    async def no(*a, **k):
        raise AssertionError("re-identified on an unclear case")

    monkeypatch.setattr(dn, "reidentify", no)
    if case == "old-folder-still-there":
        old.mkdir(parents=True)                       # something else lives there now
        (old / dn.IDENTITY_FILE_NAME).write_text(
            "instance_id 9f8e7d6c-0000-4000-8000-000000000002\n", encoding="utf-8")
    row_stamp = stamp if case == "old-folder-still-there" else "c0" * 6

    async def rows(sfx):
        return [(f"domovoi-mpd-kitchen-{SFX_A}", row_stamp, str(old), time.time() - 3600)]

    with caplog.at_level(logging.INFO, logger="domovoi.docker_names"):
        assert await dn.check_home_copy(list_stamped=rows) is False
    assert "can't tell whether this house is a copy" in (dn.problem() or "")
    assert [r for r in caplog.records if r.levelno >= logging.ERROR]
