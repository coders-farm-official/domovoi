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


# ─── the new-identity command: never under a running core ────────────────
# Its port is always a throwaway one here: a listener this test opens, or a
# port nothing listens on. Never the house's (6369/6370).

def _dead_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                          # nothing listens there now
    return port


class _Tty:
    def __init__(self, answer: str = "", tty: bool = True) -> None:
        self.answer, self.tty = answer, tty

    def isatty(self) -> bool:
        return self.tty

    def readline(self) -> str:
        return self.answer


def _identity_file(tmp_path) -> Path:
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    return f


@requires_db
async def test_it_refuses_while_the_core_answers(db_session, tmp_path) -> None:
    import socket

    f = _identity_file(tmp_path)
    before = await dn.load(file=f)
    dn.reset_for_tests()
    lines: list[str] = []
    with socket.socket() as srv:                       # a stand-in core on a throwaway port
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        rc = await dn.new_identity_cli(["new-identity", "--yes"], file=f, port=port, out=lines.append)
    assert rc == 2 and "core is running" in lines[0]
    dn.reset_for_tests()
    assert await dn.load(file=f) == before             # nothing changed


@requires_db
async def test_with_the_core_stopped_and_yes_it_gives_this_house_its_own(db_session, tmp_path) -> None:
    f = _identity_file(tmp_path)
    before = await dn.load(file=f)
    dn.reset_for_tests()
    lines: list[str] = []
    rc = await dn.new_identity_cli(["new-identity", "--yes"], file=f, port=_dead_port(),
                                   out=lines.append)
    after = dn.suffix()
    assert rc == 0 and after != before
    assert any(before in line and after in line for line in lines)      # says old and new
    assert f"suffix {after}" in f.read_text(encoding="utf-8")


@requires_db
async def test_with_no_terminal_and_no_yes_it_refuses(db_session, tmp_path) -> None:
    f = _identity_file(tmp_path)
    before = await dn.load(file=f)
    dn.reset_for_tests()
    lines: list[str] = []
    rc = await dn.new_identity_cli(["new-identity"], file=f, port=_dead_port(),
                                   stdin=_Tty(tty=False), out=lines.append)
    assert rc == 2 and "no terminal" in lines[-1]
    assert dn.suffix() == before


@requires_db
async def test_at_a_terminal_it_asks_and_only_yes_goes_on(db_session, tmp_path) -> None:
    f = _identity_file(tmp_path)
    before = await dn.load(file=f)
    dn.reset_for_tests()
    rc = await dn.new_identity_cli(["new-identity"], file=f, port=_dead_port(),
                                   stdin=_Tty("no\n"), out=lambda line: None)
    assert rc == 1 and dn.suffix() == before
    rc = await dn.new_identity_cli(["new-identity"], file=f, port=_dead_port(),
                                   stdin=_Tty("yes\n"), out=lambda line: None)
    assert rc == 0 and dn.suffix() != before


def test_core_is_stopped_skips_the_port_check(monkeypatch) -> None:
    import asyncio

    seen: list[int] = []
    monkeypatch.setattr(dn, "core_answers", lambda port, **k: seen.append(port) or True)

    async def load(*a, **k):
        raise RuntimeError("got past the check")

    monkeypatch.setattr(dn, "load", load)
    with pytest.raises(RuntimeError, match="got past the check"):
        asyncio.run(dn.new_identity_cli(["new-identity", "--yes", "--core-is-stopped"],
                                        port=_dead_port(), out=lambda line: None))
    assert seen == []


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


# ─── R8-DOCKER-1: a copy beside an original with no labelled container ───

@requires_db
async def test_a_copy_whose_original_folder_is_there_takes_its_own_identity_before_any_container(
        db_session, tmp_path, monkeypatch) -> None:
    orig = tmp_path / "home" / ".domovoi"
    orig_file = _house_file(orig)
    dn.reset_for_tests()
    await dn.load(file=orig_file)                     # the database now holds HOUSE_A
    dn.reset_for_tests()
    copy = tmp_path / "home-copy" / ".domovoi"
    copy.mkdir(parents=True)
    copy_file = copy / dn.IDENTITY_FILE_NAME
    copy_file.write_text(orig_file.read_text(encoding="utf-8"), encoding="utf-8")

    seen: list[str | None] = []

    async def fake_docker(*args, **kw):               # never a real docker
        seen.append(dn.suffix())
        return 0, "", ""

    async def fake_stamped(sfx):
        seen.append(dn.suffix())
        return []                                     # the original has no labelled container

    async def fake_mounts(name):
        seen.append(dn.suffix())
        return None

    monkeypatch.setattr(dn, "identity_file", lambda: copy_file)
    monkeypatch.setattr(dn, "_docker", fake_docker)
    monkeypatch.setattr(dn, "_docker_present", lambda: True)
    monkeypatch.setattr(dn, "docker_stamped", fake_stamped)
    monkeypatch.setattr(dn, "docker_mounts", fake_mounts)
    dn._STATE.required = True
    assert await dn.settle(use_docker=True)
    assert dn.suffix() != SFX_A
    assert seen and SFX_A not in seen                 # no container call under the original's identity
    assert dn.read_identity_file(copy_file)[0] == dn._STATE.instance_id != HOUSE_A
    assert dn.read_identity_file(orig_file)[0] == HOUSE_A      # the original's file is untouched
    assert dn._STATE.notice and "copy" in dn._STATE.notice


@requires_db
async def test_the_original_in_its_own_folder_keeps_its_identity(db_session, tmp_path) -> None:
    orig = tmp_path / "home" / ".domovoi"
    orig_file = _house_file(orig)
    dn.reset_for_tests()
    await dn.load(file=orig_file)
    assert dn.suffix() == SFX_A and dn._STATE.notice is None
    dn.reset_for_tests()
    assert await dn.load(file=orig_file) == SFX_A            # and the next boot


@requires_db
async def test_a_moved_folder_keeps_its_identity_through_load(db_session, tmp_path) -> None:
    old, g, _ = _move(tmp_path)
    dn.reset_for_tests()
    async with dn._session() as s:
        from sqlalchemy import text
        await s.execute(text("INSERT INTO house_identity (id, instance_id) VALUES (1, :i) "
                             "ON CONFLICT (id) DO UPDATE SET instance_id = :i"), {"i": HOUSE_A})
    assert await dn.load(file=g) == SFX_A
    assert dn._STATE.moved_from is not None
