"""Only this house's own music players are stopped, removed, made again or
started (Testing's DKR-4, domovoi/docker_names.py player_refusal).

A restored copy of a house on the same machine, whose ownership the copy
check couldn't settle (the original's docker-names.txt unreadable), said on
Health that it "changes nothing", yet its start removed the original's
RUNNING player and made it again for the copy's music folder. Now every
path of the provisioner that touches an existing container asks first:

* stamped with this house's own home stamp: as before;
* an older core's bare, unstamped player (the owner's houses): as before,
  while no copy check is unclear;
* stamped for another data folder, labelled for another house, anything
  unstamped while a copy check is unclear, anything while the identity is
  unknown: left exactly as it is, and Health says which player and what an
  admin can do.

Docker and the database are fakes throughout."""

from __future__ import annotations

import os
import json
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from domovoi import docker_names as dn
from domovoi import mpd_provisioner as mp
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_mpd_self_heal import guard_env  # noqa: F401 — the guard fixture

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"
SFX_A = "1a2b3c4d"
NAME = f"domovoi-mpd-kitchen-{SFX_A}"
OLD_MUSIC, NEW_MUSIC = "/srv/a-music", "/srv/c-music"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    from domovoi.container_guard import holds

    holds.clear()                      # a room held by one test hides its player from the guard in the next
    dn.reset_for_tests()
    mp.reset_self_heal()
    mp._port_problems.clear()
    monkeypatch.setattr(mp, "run_user", lambda: "1000:1000")
    monkeypatch.setattr(mp, "run_groups", lambda: [])
    monkeypatch.setattr(mp, "_nested_mountpoints", lambda music_dir: [])

    async def after(room_id, port):
        return None

    monkeypatch.setattr(mp, "_after_start", after)
    yield
    from domovoi.container_guard import holds

    holds.clear()                      # a room held by one test hides its player from the guard in the next
    dn.reset_for_tests()
    mp.reset_self_heal()
    mp._port_problems.clear()


class _Docker:
    """Containers by name: labels, state, /music source, control-port
    address, image. Every command recorded."""

    def __init__(self, monkeypatch, **containers: dict[str, Any]) -> None:
        self.containers = {n: dict(c) for n, c in containers.items()}
        self.calls: list[tuple[str, ...]] = []
        self.run_error: str | None = None
        monkeypatch.setattr(mp, "_run_docker", self)

    def acts(self) -> list[tuple[str, ...]]:
        """What changed anything: stop, rm, start, run -d."""
        return [c for c in self.calls if c[0] in ("stop", "rm", "start", "rename")
                or c[:2] == ("run", "-d")]

    async def __call__(self, *args: str, timeout: float = 60.0) -> tuple[int, str, str]:
        self.calls.append(args)
        name = args[-1]
        c = self.containers.get(name)
        if args[0] == "inspect":
            fmt = args[2]
            if c is None:
                return 1, "", f"Error: No such object: {name}"
            if fmt == "{{.State.Status}}":
                return 0, c.get("state", "running") + "\n", ""
            if fmt == "{{json .HostConfig.PortBindings}}":
                return 0, json.dumps({"6600/tcp": [{"HostIp": c.get("bind", mp._CONTROL_BIND)}]}), ""
            if fmt == "{{json .Config.Labels}}":
                return 0, json.dumps(c.get("labels", {})), ""
            if fmt == "{{json .NetworkSettings.Ports}}":
                return 0, json.dumps({"6600/tcp": [{"HostPort": "6650"}]}), ""
            if fmt == "{{.Image}}":
                return 0, c.get("image", "sha256:old") + "\n", ""
            if 'eq .Destination "/music"' in fmt:
                return 0, c.get("music", OLD_MUSIC) + "\n", ""
            return 0, "", ""
        if args[0] == "rm":
            self.containers.pop(name, None)
            return 0, "", ""
        if args[:2] == ("run", "-d"):
            if self.run_error:
                return 125, "", self.run_error
            made = args[args.index("--name") + 1]
            self.containers[made] = {"state": "running", "labels": {}, "music": NEW_MUSIC}
            return 0, "id\n", ""
        return 0, "", ""


def _stamped(stamp: str, home_dir: str, *, house: str = SFX_A, **kw) -> dict[str, Any]:
    return {"labels": {dn.HOUSE_LABEL: house, dn.HOME_LABEL: stamp, dn.HOME_DIR_LABEL: home_dir}, **kw}


def _house_c(tmp_path: Path) -> tuple[Path, Path]:
    """House C, a copy of A on the same machine: A's folder exists, C's is
    this house. Returns (A's folder, C's folder)."""
    a = tmp_path / "a" / ".domovoi"
    c = tmp_path / "c" / ".domovoi"
    a.mkdir(parents=True)
    c.mkdir(parents=True)
    dn.set_for_tests(HOUSE_A, required=True)
    dn._set_home(c / dn.IDENTITY_FILE_NAME)
    return a, c


A_STAMP = "a0" * 6


async def _ambiguous(tmp_path: Path) -> Path:
    """DKR-4's ambiguous case: A's player carries this house's suffix and
    A's stamp, and A's docker-names.txt can't be read (hidden), so the copy
    check can't tell: a Health line, no new identity."""
    a, _ = _house_c(tmp_path)

    async def rows(sfx):
        return [(NAME, A_STAMP, str(a), time.time() - 3600)]

    assert await dn.check_home_copy(list_stamped=rows) is False
    assert "makes no container" in (dn._STATE.home_problem or "")
    return a


async def _warm(name: str = NAME, music_dir: str = NEW_MUSIC) -> None:
    """What warm_known_rooms asks of a room's player at the core's start."""
    await mp._ensure_container(name=name, image="domovoi-mpd:latest", control_port=6650,
                               http_port=8050, music_dir=music_dir, volume_name="v",
                               check_music_mount=True, room_id="kitchen")


# ─── the music-folder change at the start (DKR-4 itself) ──────────────────

async def test_ambiguous_a_music_folder_change_remakes_nothing_and_health_says_so(
        monkeypatch, tmp_path) -> None:
    a = await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a))})
    await _warm()
    assert docker.acts() == [], "the original's running player is never removed"
    assert NAME in docker.containers
    lines = [text for tone, text in dn.problems() if tone == "err"]
    assert any("makes no container" in t for t in lines)              # the copy check's line
    (mine,) = [t for t in lines if t.startswith("Domovoi left the music player")]
    assert mine == mp.ownership_line(
        NAME, "making it again for the new music folder",
        "Domovoi can't tell yet whether this house is a copy of another Domovoi on this machine, "
        "and this player doesn't carry this house's own home stamp")
    assert "new-identity" in mine and f"docker rm -f {NAME}" in mine and "LINUX_HOST.md" in mine


async def test_ambiguous_an_unstamped_player_is_left_alone_too(monkeypatch, tmp_path) -> None:
    await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: {"labels": {}}})
    await _warm()
    assert docker.acts() == []
    assert any(NAME in t for t in mp.ownership_problems())


async def test_ambiguous_an_own_stamped_player_keeps_playing_until_it_can_be_made_again(
        monkeypatch, tmp_path) -> None:
    """Its own, but a remake removes and then MAKES, and an unresolved copy
    makes nothing (DKR-4 re-run): it keeps playing the old folder, said on
    Health, and is remade once the doubt is settled."""
    await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: _stamped(dn._STATE.home, dn._STATE.home_dir)})
    await _warm()
    assert docker.acts() == [] and NAME in docker.containers
    assert any("instead of making it again for the new music folder" in t
               for t in mp.ownership_problems())
    dn._STATE.home_problem = None
    await _warm()
    assert ("rm", "-f", NAME) in docker.acts() and docker.acts()[-1][:2] == ("run", "-d")
    assert mp.ownership_problems() == []


@pytest.mark.parametrize("labels", [
    {dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: A_STAMP, dn.HOME_DIR_LABEL: "/home/other/.domovoi"},
    {dn.HOUSE_LABEL: "0badc0de"},
    {dn.HOUSE_LABEL: "0badc0de", dn.HOME_LABEL: A_STAMP, dn.HOME_DIR_LABEL: "/home/other/.domovoi"},
], ids=["another-folder's-stamp", "another-house's-label", "both"])
async def test_a_foreign_player_is_untouched(monkeypatch, tmp_path, labels) -> None:
    _house_c(tmp_path)                                  # nothing unclear
    docker = _Docker(monkeypatch, **{NAME: {"labels": labels}})
    await _warm()
    assert docker.acts() == []
    (line,) = mp.ownership_problems()
    assert line.startswith(f"Domovoi left the music player {NAME} exactly as it is")
    assert ("another data folder" in line) or ("another house (0badc0de)" in line)


async def test_an_own_stamped_player_is_remade_as_before(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: _stamped(dn._STATE.home, dn._STATE.home_dir)})
    await _warm()
    assert [c[0] for c in docker.acts()] == ["rm", "run"]
    assert docker.containers[NAME]["music"] == NEW_MUSIC
    assert dn.problems() == []


async def test_a_legacy_bare_player_is_remade_as_before(monkeypatch, tmp_path) -> None:
    """The owner's houses: bare, unstamped players recorded in mpd_rooms,
    no new identity ever; a music-folder change remakes their own player."""
    _house_c(tmp_path)
    bare = "domovoi-mpd-kitchen"
    docker = _Docker(monkeypatch, **{bare: {"labels": {"domovoi.mpd-conf": "x"}}})
    await _warm(bare)
    assert [c[0] for c in docker.acts()] == ["rm", "run"]
    assert dn.problems() == []


async def test_a_player_stamped_for_the_folder_this_house_moved_from_is_remade(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    old_dir = str(tmp_path / "gone" / ".domovoi")
    stamp = dn.home_stamp(old_dir, dn._STATE.home_salt)
    docker = _Docker(monkeypatch, **{NAME: _stamped(stamp, old_dir)})
    await _warm()
    assert [c[0] for c in docker.acts()] == ["rm", "run"]


async def test_nothing_is_touched_while_the_identity_is_unknown(monkeypatch) -> None:
    dn.set_for_tests(HOUSE_A, required=True, verified=False)
    docker = _Docker(monkeypatch, **{"domovoi-mpd-kitchen": {"labels": {}}})
    await _warm("domovoi-mpd-kitchen")
    assert docker.acts() == []
    assert any("identity isn't known yet" in t for t in mp.ownership_problems())


def _labels_unread(monkeypatch, docker: "_Docker") -> None:
    """Docker answers everything but the labels (a transient inspect error)."""
    real = docker.__call__

    async def no_labels(*args, timeout=60.0):
        if args[0] == "inspect" and args[2] == "{{json .Config.Labels}}":
            docker.calls.append(args)
            return 1, "", "Cannot connect to the Docker daemon"
        return await real(*args, timeout=timeout)

    monkeypatch.setattr(mp, "_run_docker", no_labels)


async def test_docker_that_can_t_say_whose_it_is_remakes_nothing_and_fails_the_warm(
        monkeypatch, tmp_path) -> None:
    """Not counted done: the warm fails, so its retry looks again."""
    _house_c(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: {"labels": {}}})
    _labels_unread(monkeypatch, docker)
    with pytest.raises(mp.OwnershipUnknown):
        await _warm()
    assert docker.acts() == [] and mp.ownership_problems() == []


async def test_an_older_mpd_conf_stays_pending_while_docker_can_t_say_whose(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: {"labels": {}, "music": NEW_MUSIC}})
    _labels_unread(monkeypatch, docker)

    async def verdict(*a, **k):
        return "recreate", "older"

    monkeypatch.setattr(mp, "_conf_verdict", verdict)
    await mp._ensure_container(name=NAME, image="i", control_port=6650, http_port=8050,
                               music_dir=NEW_MUSIC, volume_name="v", room_id="kitchen", check_conf=True)
    assert docker.acts() == []
    assert mp.conf_pending() == {"kitchen": (6650, 8050, NAME)}


async def test_a_player_made_for_this_data_folder_is_ours_after_a_new_salt(monkeypatch, tmp_path) -> None:
    """docker-names.txt lost or rewritten: a new salt, so an own player's
    older stamp no longer matches, but its home-dir is this folder."""
    _house_c(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: _stamped("0f" * 6, dn._STATE.home_dir)})
    await _warm()
    assert [c[0] for c in docker.acts()] == ["rm", "run"]
    assert mp.ownership_problems() == []


async def test_a_line_left_by_a_refusal_goes_once_this_house_makes_the_player(monkeypatch, tmp_path) -> None:
    """The admin removed the player as Health said; the next make clears it."""
    a = await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a))})
    await _warm()
    assert mp.ownership_problems()
    del docker.containers[NAME]                         # docker rm -f NAME, by the admin
    dn._STATE.home_problem = None                       # and the copy question with it
    await _warm()
    assert mp.ownership_problems() == []


# ─── the provisioner's other paths ───────────────────────────────────────

async def test_a_foreign_player_on_every_interface_is_not_remade(monkeypatch, tmp_path) -> None:
    a = await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a), bind="", music=NEW_MUSIC)})
    await mp._ensure_container(name=NAME, image="i", control_port=6650, http_port=8050,
                               music_dir=NEW_MUSIC, volume_name="v", room_id="kitchen")
    assert docker.acts() == []
    assert any("control port on this machine only" in t for t in mp.ownership_problems())


async def test_a_legacy_player_on_every_interface_is_still_remade(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    docker = _Docker(monkeypatch, **{"domovoi-mpd-kitchen": {"labels": {}, "bind": ""}})
    await mp._ensure_container(name="domovoi-mpd-kitchen", image="i", control_port=6650,
                               http_port=8050, music_dir=OLD_MUSIC, volume_name="v", room_id="kitchen")
    assert [c[0] for c in docker.acts()] == ["rm", "run"]


async def test_a_foreign_player_on_an_older_mpd_conf_is_not_remade(monkeypatch, tmp_path) -> None:
    a = await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a), music=NEW_MUSIC)})

    async def verdict(*a, **k):
        return "recreate", "older"

    monkeypatch.setattr(mp, "_conf_verdict", verdict)
    await mp._ensure_container(name=NAME, image="i", control_port=6650, http_port=8050,
                               music_dir=NEW_MUSIC, volume_name="v", room_id="kitchen", check_conf=True)
    assert docker.acts() == [] and "kitchen" not in mp.conf_pending()
    assert any("with the new mpd.conf" in t for t in mp.ownership_problems())


async def test_a_foreign_stopped_player_is_not_started(monkeypatch, tmp_path) -> None:
    a = await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a), state="exited", music=NEW_MUSIC)})
    with pytest.raises(RuntimeError, match="not provably this house's own"):
        await mp._ensure_container(name=NAME, image="i", control_port=6650, http_port=8050,
                                   music_dir=NEW_MUSIC, volume_name="v", room_id="kitchen")
    assert docker.acts() == []


async def test_a_stopped_legacy_player_is_started_as_before(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    docker = _Docker(monkeypatch, **{"domovoi-mpd-kitchen": {"labels": {}, "state": "exited"}})
    await mp._ensure_container(name="domovoi-mpd-kitchen", image="i", control_port=6650,
                               http_port=8050, music_dir=OLD_MUSIC, volume_name="v", room_id="kitchen")
    assert docker.acts() == [("start", "--", "domovoi-mpd-kitchen")]


async def test_a_name_taken_meanwhile_is_never_removed_after_a_failed_run(monkeypatch) -> None:
    docker = _Docker(monkeypatch)
    docker.run_error = (f'docker: Error response from daemon: Conflict. The container name "/{NAME}" '
                        'is already in use by container "2cc7c9dd".')
    with pytest.raises(RuntimeError, match="already in use"):
        await mp._create_container(name=NAME, image="i", control_port=6650, http_port=8050,
                                   music_dir=NEW_MUSIC, volume_name="v")
    assert not [c for c in docker.calls if c[0] == "rm"]


async def test_the_self_heal_starts_no_foreign_player(monkeypatch, tmp_path) -> None:
    from domovoi.tests.test_mpd_self_heal import room_player

    a = await _ambiguous(tmp_path)
    obs = room_player(NAME, labels={dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: A_STAMP,
                                    dn.HOME_DIR_LABEL: str(a)})
    started: list[str] = []

    async def inspect(target):
        return obs

    async def none(*a, **k):
        return None

    async def trusted():
        return {obs.image_id}

    async def start(target):
        started.append(target)

    monkeypatch.setattr(mp, "_inspect_room", inspect)
    monkeypatch.setattr(mp, "frozen_by", none)
    monkeypatch.setattr(mp, "_trusted_image_ids", trusted)
    monkeypatch.setattr(mp, "_start_container", start)
    assert await mp.start_stopped_room("kitchen", NAME, why="test") == "refused"
    assert started == []
    assert any("instead of starting it" in t for t in mp.ownership_problems())
    # This house's own (its stamp) is started as before.
    mp._ownership_problems.clear()
    obs = room_player(NAME, labels={dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: dn._STATE.home,
                                    dn.HOME_DIR_LABEL: dn._STATE.home_dir})
    assert await mp.start_stopped_room("kitchen", NAME, why="test") == "started"
    assert started == [obs.id]


# The paths that read mpd_rooms: a stand-in database.

class _Result:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows, self.rowcount = rows, len(rows)

    def all(self):
        return self.rows

    def scalar(self):
        return self.rows[0][0] if self.rows else None

    def first(self):
        return self.rows[0] if self.rows else None


_DELETES: list[str] = []


def _note_deletes(monkeypatch, into: list[str]) -> None:
    """mpd_rooms rows the stand-in database deleted go into ``into``."""
    global _DELETES
    monkeypatch.setattr(sys.modules[__name__], "_DELETES", into)


def _db(monkeypatch, room: tuple) -> None:
    from domovoi.db import session as db_session

    class _S:
        async def execute(self, stmt, params=None):
            sql = str(stmt)
            if sql.startswith("SELECT container_name"):
                return _Result([(room[3],)])
            if sql.startswith("DELETE"):
                _DELETES.append(str((params or {}).get("r")))
                return _Result([(1,)])
            return _Result([room])

    @asynccontextmanager
    async def scope():
        yield _S()

    monkeypatch.setattr(db_session, "session_scope", scope)


async def test_moved_media_folders_remake_no_foreign_player(monkeypatch, tmp_path) -> None:
    a = await _ambiguous(tmp_path)
    _db(monkeypatch, ("kitchen", 6650, 8050, NAME))
    docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a))})
    (entry,) = await mp.recreate_rooms("the media folders moved")
    assert "not provably this house's own" in entry["error"]
    assert docker.acts() == []


async def test_moved_media_folders_remake_a_legacy_player_as_before(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    _db(monkeypatch, ("kitchen", 6650, 8050, "domovoi-mpd-kitchen"))
    docker = _Docker(monkeypatch, **{"domovoi-mpd-kitchen": {"labels": {}}})
    (entry,) = await mp.recreate_rooms("the media folders moved")
    assert entry["error"] is None
    assert [c[0] for c in docker.acts()] == ["rm", "run"]


async def test_the_image_rebuild_moves_no_foreign_player(monkeypatch, tmp_path) -> None:
    from domovoi import self_restart
    from domovoi.container_guard import engine

    a = await _ambiguous(tmp_path)
    _db(monkeypatch, ("kitchen", 6650, 8050, NAME))
    docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a), music=NEW_MUSIC)})

    async def none(*a, **k):
        return None

    async def image_id(tag):
        return "sha256:new"

    async def baseline(*a, **k):
        return "recorded"

    monkeypatch.setattr(mp, "rebuild_unavailable", lambda: None)
    monkeypatch.setattr(self_restart, "underway", lambda: False)
    monkeypatch.setattr(mp, "_build_image", none)
    monkeypatch.setattr(mp, "_image_id", image_id)
    monkeypatch.setattr(engine, "note_mpd_image", baseline)
    out = await mp.rebuild_image()
    (entry,) = out["rooms"]
    assert entry["recreated"] is False and "not provably this house's own" in entry["error"]
    assert docker.acts() == []
    assert any("rebuilt image" in t for t in mp.ownership_problems())


async def test_retiring_a_room_with_a_foreign_player_is_refused_before_anything_changes(
        monkeypatch, tmp_path) -> None:
    a = await _ambiguous(tmp_path)
    deleted: list[str] = []
    _db(monkeypatch, ("kitchen", 6650, 8050, NAME))
    _note_deletes(monkeypatch, deleted)
    docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a))})
    with pytest.raises(mp.RetireRefused) as got:
        await mp.remove_room("kitchen")
    assert got.value.kind == "not_ours" and str(got.value) == mp.RETIRE_NOT_OURS
    assert docker.acts() == [] and NAME in docker.containers and deleted == []
    assert any("removing it with its room" in t for t in mp.ownership_problems())


@pytest.mark.parametrize("fails", ["presence", "labels", "rm"])
async def test_retiring_while_docker_doesn_t_answer_changes_nothing_and_says_so(
        monkeypatch, tmp_path, fails) -> None:
    _house_c(tmp_path)
    deleted: list[str] = []
    bare = "domovoi-mpd-kitchen"
    _db(monkeypatch, ("kitchen", 6650, 8050, bare))
    _note_deletes(monkeypatch, deleted)
    docker = _Docker(monkeypatch, **{bare: {"labels": {}}})
    real = docker.__call__

    async def flaky(*args, timeout=60.0):
        hit = ((fails == "presence" and args[0] == "inspect" and args[2] == "{{.State.Status}}")
               or (fails == "labels" and args[0] == "inspect" and args[2] == "{{json .Config.Labels}}")
               or (fails == "rm" and args[0] == "rm"))
        if hit:
            docker.calls.append(args)
            return 1, "", "Cannot connect to the Docker daemon"
        return await real(*args, timeout=timeout)

    monkeypatch.setattr(mp, "_run_docker", flaky)
    with pytest.raises(mp.RetireRefused) as got:
        await mp.remove_room("kitchen")
    assert got.value.kind == "docker" and deleted == [] and bare in docker.containers
    (line,) = mp.ownership_problems()
    assert line.startswith("Domovoi couldn't retire the room kitchen") and "Docker is running" in line
    # Docker answers again: the retirement goes through and the line goes.
    monkeypatch.setattr(mp, "_run_docker", docker)
    assert await mp.remove_room("kitchen") == {"container": True, "row": True}
    assert deleted == ["kitchen"] and mp.ownership_problems() == []


async def test_retiring_a_legacy_room_removes_its_player_as_before(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    _db(monkeypatch, ("kitchen", 6650, 8050, "domovoi-mpd-kitchen"))
    docker = _Docker(monkeypatch, **{"domovoi-mpd-kitchen": {"labels": {}}})
    out = await mp.remove_room("kitchen")
    assert out == {"container": True, "row": True}
    assert docker.acts() == [("rm", "-f", "domovoi-mpd-kitchen")]


async def test_retiring_a_room_whose_player_is_already_gone_needs_no_docker_rm(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    _db(monkeypatch, ("kitchen", 6650, 8050, "domovoi-mpd-kitchen"))
    docker = _Docker(monkeypatch)
    assert await mp.remove_room("kitchen") == {"container": False, "row": True}
    assert docker.acts() == []


# The satellite purge (DELETE /v1/admin/satellites/{room}?purge=true): the
# player first, then the satellite's records; a refusal changes nothing.

async def _purge(monkeypatch, room: str = "kitchen") -> tuple[Any, list[str]]:
    from types import SimpleNamespace

    from domovoi import command_captures, support_sessions
    from domovoi import main as core_main
    from domovoi.db import repositories

    touched: list[str] = []

    def note(what):
        async def f(self, room_id, *a, **k):
            touched.append(what)
            return True
        return f

    monkeypatch.setattr(repositories.SatellitesRepository, "delete", note("satellite"))
    monkeypatch.setattr(repositories.SatellitePairingRepository, "reset_pairing", note("pairing"))
    monkeypatch.setattr(repositories.SatelliteApprovalRepository, "reject", note("approval"))

    async def nothing(*a, **k):
        return 0

    class _Mgr:
        async def end_for_satellite(self, *a, **k):
            return None

    monkeypatch.setattr(core_main, "_close_room_session", nothing)
    monkeypatch.setattr(core_main, "_forget_timer_scope", nothing)
    monkeypatch.setattr(command_captures, "forget_room", nothing)
    monkeypatch.setattr(support_sessions, "get_manager", lambda app: _Mgr())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(active_sessions={})))
    try:
        out = await core_main.admin_delete_satellite(room, request, purge=True)
    except Exception as e:  # noqa: BLE001 — the test reads it
        out = e
    return out, touched


async def _mpd_row(name: str) -> None:
    from sqlalchemy import text

    async with dn._session() as s:
        await s.execute(text("DELETE FROM mpd_rooms WHERE room_id = 'kitchen'"))
        await s.execute(text("INSERT INTO mpd_rooms (room_id, control_port, http_port, container_name) "
                             "VALUES ('kitchen', 6900, 8300, :n)"), {"n": name})


async def _mpd_row_there() -> bool:
    from sqlalchemy import text

    async with dn._session() as s:
        return (await s.execute(text("SELECT 1 FROM mpd_rooms WHERE room_id = 'kitchen'"))).first() is not None


@requires_db
@pytest.mark.parametrize("case,status", [("not-ours", 409), ("docker", 503)])
async def test_a_refused_purge_touches_no_satellite_record(db_session, monkeypatch, tmp_path,
                                                           case, status) -> None:
    from fastapi import HTTPException

    try:
        if case == "not-ours":
            a = await _ambiguous(tmp_path)
            await _mpd_row(NAME)
            docker = _Docker(monkeypatch, **{NAME: _stamped(A_STAMP, str(a))})
        else:
            _house_c(tmp_path)
            await _mpd_row("domovoi-mpd-kitchen")
            docker = _Docker(monkeypatch, **{"domovoi-mpd-kitchen": {"labels": {}}})

            async def down(*args, timeout=60.0):
                return 1, "", "Cannot connect to the Docker daemon"

            monkeypatch.setattr(mp, "_run_docker", down)
        out, touched = await _purge(monkeypatch)
        assert isinstance(out, HTTPException) and out.status_code == status
        assert out.detail == (mp.RETIRE_NOT_OURS if case == "not-ours" else mp.RETIRE_DOCKER)
        assert "/" not in out.detail and SFX_A not in out.detail      # shown as is by the dashboard
        assert touched == [] and await _mpd_row_there() and docker.acts() == []
    finally:
        async with dn._session() as s:
            from sqlalchemy import text

            await s.execute(text("DELETE FROM mpd_rooms WHERE room_id = 'kitchen'"))


@requires_db
async def test_a_legacy_house_s_purge_works_as_before(db_session, monkeypatch, tmp_path) -> None:
    try:
        _house_c(tmp_path)
        await _mpd_row("domovoi-mpd-kitchen")
        docker = _Docker(monkeypatch, **{"domovoi-mpd-kitchen": {"labels": {}}})
        out, touched = await _purge(monkeypatch)
        assert out == {"room_id": "kitchen", "purged": True, "deleted": True}
        assert touched == ["satellite", "pairing", "approval"]
        assert not await _mpd_row_there() and docker.acts() == [("rm", "-f", "domovoi-mpd-kitchen")]
    finally:
        async with dn._session() as s:
            from sqlalchemy import text

            await s.execute(text("DELETE FROM mpd_rooms WHERE room_id = 'kitchen'"))


# ─── the container guard ─────────────────────────────────────────────────

def test_the_guard_s_judge_is_the_provisioner_s(tmp_path) -> None:
    """The guard's auto-start (engine._auto_start) asks
    docker_names.player_refusal of the container's labels before it starts
    anything; the cases it answers."""
    _house_c(tmp_path)
    own = {dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: dn._STATE.home, dn.HOME_DIR_LABEL: dn._STATE.home_dir}
    other = {dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: A_STAMP, dn.HOME_DIR_LABEL: "/x/.domovoi"}
    assert dn.player_refusal(own) is None
    assert dn.player_refusal({}) is None
    assert "another data folder" in (dn.player_refusal(other) or "")
    assert "another house" in (dn.player_refusal({dn.HOUSE_LABEL: "0badc0de"}) or "")
    dn._STATE.home_problem = "unclear"
    assert dn.player_refusal(own) is None
    assert "can't tell yet" in (dn.player_refusal({}) or "")


@requires_db
async def _no_detail_for_everyone(monkeypatch, summary: str) -> None:
    from domovoi import house_check
    from domovoi.container_guard import store
    from domovoi.db import session as db_session

    async def rows(s):
        return [{"id": 1, "class": "failure", "severity": "error", "summary": summary,
                 "resolved_at": None, "acknowledged_at": None}]

    @asynccontextmanager
    async def scope():
        yield None

    monkeypatch.setattr(store, "recent_incidents", rows)
    monkeypatch.setattr(db_session, "session_scope", scope)
    containers = await house_check.check_containers()
    names = await house_check.check_docker_names(admin=False)
    for text in (containers.text, containers.say, names.text, names.say):
        assert "/home/" not in text and SFX_A not in text and "domovoi-mpd" not in text, text


async def test_the_guard_starts_no_foreign_stopped_player(guard_env, monkeypatch, tmp_path) -> None:
    from domovoi.container_guard import engine
    from domovoi.tests.test_mpd_self_heal import _check, stopped_player

    guard, docker, clock, _, starts, _ = guard_env
    _house_c(tmp_path)
    docker.show(stopped_player(labels={dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: A_STAMP,
                                       dn.HOME_DIR_LABEL: "/home/other/.domovoi"}))
    status = await _check(guard, clock)
    assert starts == []
    (finding,) = status["findings"]
    assert finding["summary"].endswith(engine.NOT_OURS_NOTE)
    assert "/home/other" not in finding["summary"] and SFX_A not in finding["summary"]
    assert any("another data folder" in t for t in mp.ownership_problems())
    # This house's own is started as before.
    docker.show(stopped_player(labels={dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: dn._STATE.home,
                                       dn.HOME_DIR_LABEL: dn._STATE.home_dir}))
    await _check(guard, clock)
    assert len(starts) == 1
    # Everyone's Health and the voice read the incident's summary: no path,
    # no suffix. An admin's Docker names line has the reason.
    await _no_detail_for_everyone(monkeypatch, finding["summary"])


# ─── Friend Houses' copy check: only a real doubt holds the players back ──

OPAQUE = "/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/domovoi/0123abcd"


def _fh(table: dict[str, list[str]]):
    async def look(name):
        return [(src, "/var/lib/fh") for src in table.get(name, [])]
    return look


async def test_a_lone_unreadable_fh_mount_doesn_t_hold_back_the_owner_s_bare_players(
        monkeypatch, tmp_path) -> None:
    """Docker Desktop's WSL sources are always opaque: a pre-1.6.0 house
    that turns Friend Houses on keeps remaking and starting its own bare
    players (and a moved-folder one)."""
    _house_c(tmp_path)
    assert await dn.check_copy(inspect=_fh({f"domovoi-tor-{SFX_A}": [OPAQUE]}),
                               root=tmp_path / "c" / ".domovoi" / "friend-houses") is False
    assert dn._STATE.copy_problem and not dn._STATE.copy_doubt
    bare = "domovoi-mpd-kitchen"
    docker = _Docker(monkeypatch, **{bare: {"labels": {}}})
    await _warm(bare)
    assert [c[0] for c in docker.acts()] == ["rm", "run"]
    old_dir = str(tmp_path / "gone" / ".domovoi")
    moved = {"labels": {dn.HOUSE_LABEL: SFX_A, dn.HOME_DIR_LABEL: old_dir,
                        dn.HOME_LABEL: dn.home_stamp(old_dir, dn._STATE.home_salt)}, "state": "exited"}
    docker.containers[NAME] = moved
    await mp._ensure_container(name=NAME, image="i", control_port=6651, http_port=8051,
                               music_dir=OLD_MUSIC, volume_name="v", room_id="office")
    assert docker.acts()[-1] == ("start", "--", NAME)
    assert mp.ownership_problems() == []


async def test_another_house_s_fh_files_plus_an_unreadable_one_hold_back_unstamped_players(
        monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    table = {f"domovoi-tor-{SFX_A}": ["/home/b/.domovoi/friend-houses"],
             f"domovoi-fh-listener-{SFX_A}": [OPAQUE]}
    assert await dn.check_copy(inspect=_fh(table),
                               root=tmp_path / "c" / ".domovoi" / "friend-houses") is False
    assert dn._STATE.copy_problem and dn._STATE.copy_doubt
    bare = "domovoi-mpd-kitchen"
    docker = _Docker(monkeypatch, **{bare: {"labels": {}}})
    await _warm(bare)
    assert docker.acts() == []
    assert any(bare in t and "can't tell yet" in t for t in mp.ownership_problems())


async def test_fh_mounts_from_the_folder_this_house_moved_from_are_a_move_not_a_copy(
        monkeypatch, tmp_path) -> None:
    import shutil

    old = tmp_path / "home" / ".domovoi"
    old.mkdir(parents=True)
    dn.set_for_tests(HOUSE_A, required=True)
    dn._set_home(old / dn.IDENTITY_FILE_NAME)
    dn.write_identity_file((), path=old / dn.IDENTITY_FILE_NAME)
    new = tmp_path / "home2" / ".domovoi"
    shutil.copytree(old, new)
    shutil.rmtree(tmp_path / "home")
    dn.set_for_tests(HOUSE_A, required=True)
    g = new / dn.IDENTITY_FILE_NAME
    dn._set_home(g, old_folder=await dn._old_folder_state(g))
    assert dn._STATE.moved_from == str(old.resolve()) or dn._STATE.moved_from == str(old)

    async def no(*a, **k):
        raise AssertionError("re-identified after a move")

    monkeypatch.setattr(dn, "reidentify", no)
    table = {f"domovoi-tor-{SFX_A}": [(old / "friend-houses").as_posix()]}
    assert await dn.check_copy(inspect=_fh(table), root=new / "friend-houses") is False
    assert dn._STATE.copy_problem is None
    # A folder that is still there is another house's, as before.
    dn._STATE.moved_from = str(tmp_path / "elsewhere" / ".domovoi")
    (tmp_path / "elsewhere" / ".domovoi").mkdir(parents=True)
    table = {f"domovoi-tor-{SFX_A}": [(tmp_path / "elsewhere" / ".domovoi" / "friend-houses").as_posix()]}
    with pytest.raises(AssertionError, match="re-identified"):
        await dn.check_copy(inspect=_fh(table), root=new / "friend-houses")


# ─── R8M-ROOT-1: "can't look" is never "gone" ────────────────────────────

def _deny_looking_into(monkeypatch, folder) -> None:
    """os.stat refuses (PermissionError) for the folder and anything under
    it: a copy's account that may not traverse its original's home."""
    real = os.stat
    prefixes = {str(folder), str(folder.resolve())}

    def stat(path, *a, **k):
        if any(str(path).startswith(p) for p in prefixes):
            raise PermissionError(13, "denied", str(path))
        return real(path, *a, **k)

    monkeypatch.setattr(os, "stat", stat)


def test_folder_presence_tells_missing_from_cant_look(monkeypatch, tmp_path) -> None:
    here = tmp_path / "there"
    here.mkdir()
    assert dn._folder_presence(here) == "there"
    assert dn._folder_presence(tmp_path / "nope") == "gone"
    (tmp_path / "file").write_text("x", encoding="utf-8")
    assert dn._folder_presence(tmp_path / "file" / "below") == "gone"      # NotADirectoryError
    _deny_looking_into(monkeypatch, here)
    assert dn._folder_presence(here) == "cant_look"


async def test_an_original_folder_this_account_cant_look_into_is_not_a_move(monkeypatch, tmp_path) -> None:
    import shutil

    old = tmp_path / "home" / ".domovoi"
    old.mkdir(parents=True)
    dn.set_for_tests(HOUSE_A, required=True)
    dn._set_home(old / dn.IDENTITY_FILE_NAME)
    dn.write_identity_file((), path=old / dn.IDENTITY_FILE_NAME)
    new = tmp_path / "home2" / ".domovoi"
    shutil.copytree(old, new)
    g = new / dn.IDENTITY_FILE_NAME
    dn.set_for_tests(HOUSE_A, required=True)
    _deny_looking_into(monkeypatch, tmp_path / "home")
    assert await dn._old_folder_state(g) == "other"        # not "gone": the salt must not travel


async def test_check_copy_does_not_call_an_unreadable_original_a_move(monkeypatch, tmp_path) -> None:
    old = tmp_path / "home" / ".domovoi"
    old.mkdir(parents=True)
    new = tmp_path / "home2" / ".domovoi"
    new.mkdir(parents=True)
    dn.set_for_tests(HOUSE_A, required=True)
    dn._STATE.moved_from = str(old)
    _deny_looking_into(monkeypatch, old)

    async def no(*a, **k):
        raise AssertionError("re-identified")

    monkeypatch.setattr(dn, "reidentify", no)
    table = {f"domovoi-tor-{SFX_A}": [(old / "friend-houses").as_posix()]}
    # Not read as this house's own folder from before a move: treated as another house's.
    with pytest.raises(AssertionError, match="re-identified"):
        await dn.check_copy(inspect=_fh(table), root=new / "friend-houses")


async def test_is_gone_only_when_looked_at_and_missing(monkeypatch, tmp_path) -> None:
    assert await dn._is_gone(tmp_path / "nope") is True
    assert await dn._is_gone(tmp_path) is False
    _deny_looking_into(monkeypatch, tmp_path)
    assert await dn._is_gone(tmp_path / "anything") is False


async def test_check_home_copy_files_an_unreadable_original_under_doubt_not_under_moved(
        monkeypatch, tmp_path) -> None:
    old = tmp_path / "home" / ".domovoi"
    old.mkdir(parents=True)
    mine = tmp_path / "home2" / ".domovoi"
    mine.mkdir(parents=True)
    dn.set_for_tests(HOUSE_A, required=True)
    dn._set_home(mine / dn.IDENTITY_FILE_NAME)
    stamp = dn.home_stamp(str(old), dn._STATE.home_salt)
    _deny_looking_into(monkeypatch, old)

    async def rows(sfx):
        return [(f"domovoi-mpd-kitchen-{SFX_A}", stamp, str(old), time.time() - 3600)]

    assert await dn.check_home_copy(list_stamped=rows) is False
    assert dn._STATE.move_note is None                      # not "this house moved"
    assert dn.problem()                                     # the doubt is shown instead
