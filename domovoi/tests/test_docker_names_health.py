"""Docker names on Health, and a new identity that leaves the rooms working
(Testing's DKR-9 / DKR-11 re-run, domovoi/docker_names.py):

* every Health claim of docker_names reaches the house check the dashboard's
  Health, Home's card and the voice read (``/v1/house-check``), tested
  through the route;
* after ``new-identity``, this house's own old players are removed before the
  new ones bind (the room keeps its volume), another copy's are left alone,
  an unclear one is a Health line only, and a player that can't take its
  ports is never left running without them;
* end of input at the prompt is "no terminal" (exit 2).

Docker is always faked; the database tests use the lane's test database."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from domovoi import docker_names as dn
from domovoi import house_check
from domovoi.tests.auth_testkit import HEADER, bearer, install_fake_db
from domovoi.tests.conftest import requires_db

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"
SFX_A, SFX_NEW = "1a2b3c4d", "5e6f7a8b"
ADMIN_TOKEN = "admin-token"
DEVICE_TOKEN = "device-token"
STAMP = "ab" * 6


@pytest.fixture(autouse=True)
def _clean_identity():
    from domovoi import mpd_provisioner

    dn.reset_for_tests()
    mpd_provisioner._port_problems.clear()
    yield
    dn.reset_for_tests()
    mpd_provisioner._port_problems.clear()


# ─── (1) every Health claim reaches /v1/house-check ──────────────────────

async def _none(*a, **k):
    return None


def _core() -> AsyncClient:
    from domovoi.main import app as core_app

    return AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False),
                       base_url="http://test")


async def _house_check(monkeypatch, *, admin: bool) -> dict[str, Any]:
    """The route, with every OTHER check quiet (they read the database,
    the disk and the rooms; not what this test is about)."""
    for name in ("check_server", "check_speech", "check_disk", "check_rooms", "check_containers",
                 "check_update", "check_friend_houses", "check_backup"):
        monkeypatch.setattr(house_check, name, lambda *a, **k: _none())
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    async with _core() as c:
        r = await c.get("/v1/house-check",
                        headers=bearer(ADMIN_TOKEN) if admin else {HEADER: DEVICE_TOKEN})
    assert r.status_code == 200, r.text
    return r.json()


def _docker_line(answer: dict[str, Any]) -> dict[str, Any] | None:
    return next((c for c in answer["checks"] if c["key"] == "docker_names"), None)


def _set(case: str, tmp_path: Path) -> str:
    """Put one Health claim in place; returns words it must show."""
    if case == "identity-unknown":
        dn.set_for_tests(None, required=True)
        dn._STATE.problem = "Domovoi can't read this house's Docker identity from its database (x)"
        return "can't read this house's Docker identity"
    dn.set_for_tests(HOUSE_A, required=True)
    if case == "fh-unreadable":
        dn._STATE.fh_problem = "An older Friend Houses container (domovoi-tor) is on this machine"
        return "older Friend Houses container"
    if case == "copy-unclear":
        dn._STATE.copy_problem = "Domovoi can't tell which house's files its container uses"
        return "can't tell which house's files"
    if case == "home-unclear":
        dn._STATE.home_problem = "Domovoi's container x was made from another data folder"
        return "made from another data folder"
    if case == "copy-taken":
        dn._STATE.notice = "This house was a copy of the Domovoi in /home/sam/.domovoi"
        return "was a copy"
    if case == "write-failed":
        blocker = tmp_path / "not-a-folder"
        blocker.write_text("x", encoding="utf-8")
        dn.write_identity_file((), path=blocker / "docker-names.txt")
        return "can't be written"
    if case == "moved":
        dn._STATE.move_note = ("/home/alex/.domovoi", STAMP,
                               "This house's data folder moved from A to B; its room players are "
                               "being remade.")
        return "data folder moved"
    if case == "room-unclear":
        dn._STATE.room_problems = {"kitchen": "An older music player for the room kitchen, x, is "
                                              "still on this machine"}
        return "older music player for the room kitchen"
    if case == "port-taken":
        from domovoi import mpd_provisioner

        mpd_provisioner._note_port_problem(
            f"domovoi-mpd-kitchen-{SFX_A}",
            "Bind for 127.0.0.1:6900 failed: port is already allocated")
        return "127.0.0.1:6900 is already taken"
    raise AssertionError(case)


@pytest.mark.parametrize("case", ["identity-unknown", "fh-unreadable", "copy-unclear", "home-unclear",
                                  "copy-taken", "write-failed", "moved", "room-unclear", "port-taken"])
async def test_every_docker_names_claim_is_on_the_house_check(monkeypatch, tmp_path, case) -> None:
    words = _set(case, tmp_path)
    admin = await _house_check(monkeypatch, admin=True)
    line = _docker_line(admin)
    assert line is not None and words in line["text"], admin
    soft = case in ("copy-taken", "moved", "room-unclear")
    assert line["tone"] == ("warn" if soft else "err")
    assert admin["attention"] == 1
    # A household member sees that something needs attention, not the paths.
    member = await _house_check(monkeypatch, admin=False)
    mline = _docker_line(member)
    assert mline is not None and words not in mline["text"]


async def test_nothing_to_say_is_no_line(monkeypatch) -> None:
    dn.set_for_tests(HOUSE_A, required=True)
    answer = await _house_check(monkeypatch, admin=True)
    assert _docker_line(answer) is None and answer["ok"] is True


# ─── (2) a new identity leaves the rooms working ─────────────────────────

class _Docker:
    """docker_names._docker for the new-identity and boot steps: containers
    by name with labels and a volume, and volumes; a copy (``docker run ...
    cp``) copies the data, or fails with ``copy_fails``. Records every call."""

    def __init__(self, containers: dict[str, dict[str, Any]], *, volumes: dict[str, str] | None = None,
                 copy_fails: bool = False, inspect_fails: set[str] | None = None) -> None:
        self.containers = containers
        self.volumes: dict[str, str] = dict(volumes or {})      # volume -> its data
        for c in containers.values():
            self.volumes.setdefault(c["volume"], f"data of {c['volume']}")
        self.copy_fails = copy_fails
        self.inspect_fails = inspect_fails or set()
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, *args, timeout=20.0):
        self.calls.append(args)
        if args[0] == "inspect":
            name = args[-1]
            if name in self.inspect_fails:
                return 1, "", "Cannot connect to the Docker daemon"
            c = self.containers.get(name)
            if c is None:
                return 1, "", "Error: No such object: " + name
            mounts = [{"Type": "volume", "Name": c["volume"], "Destination": "/var/lib/mpd"}]
            running = "true" if c.get("running", True) else "false"
            started = c.get("started_at", "2026-01-01T00:00:00.000000000Z")
            return 0, f"{json.dumps(c['labels'])}|{json.dumps(mounts)}|{running}|{started}", ""
        if args[0] == "ps":
            f = args[args.index("--filter") + 1]
            prefix = f.split("^/?", 1)[1].replace("\\", "")
            return 0, "\n".join(n for n in self.containers if n.startswith(prefix)), ""
        if args[:2] == ("volume", "inspect"):
            return (0, "{}", "") if args[-1] in self.volumes else (1, "", "Error: no such volume")
        if args[:2] == ("volume", "create"):
            self.volumes.setdefault(args[-1], "")
            return 0, args[-1], ""
        if args[0] == "run" and "cp" in args:
            if self.copy_fails:
                return 1, "", "cp: write error: No space left on device"
            src = next(a for a in args if a.endswith(":/from:ro")).split(":")[0]
            dst = next(a for a in args if a.endswith(":/to")).split(":")[0]
            self.volumes[dst] = self.volumes[src]
            return 0, "", ""
        if args[0] == "stop":
            c = self.containers.get(args[-1])
            if c is not None and not c.get("restarts"):
                c["running"] = False
            return 0, "", ""
        if args[0] == "rm":
            self.containers.pop(args[-1], None)
        if args[:2] == ("volume", "rm"):
            self.volumes.pop(args[-1], None)
        return 0, "", ""


def _labels(house: str, stamp: str | None = None, home_dir: str | None = None) -> dict[str, str]:
    out = {dn.HOUSE_LABEL: house}
    if stamp:
        out[dn.HOME_LABEL] = stamp
    if home_dir:
        out[dn.HOME_DIR_LABEL] = home_dir
    return out


async def _room(name: str, room: str = "kitchen", ctrl: int = 6900, http: int = 8300) -> None:
    async with dn._session() as s:
        await s.execute(text("DELETE FROM mpd_rooms WHERE room_id = :r"), {"r": room})
        await s.execute(text("INSERT INTO mpd_rooms (room_id, control_port, http_port, container_name) "
                             "VALUES (:r, :c, :h, :n)"), {"r": room, "n": name, "c": ctrl, "h": http})


async def _row(room: str = "kitchen") -> tuple[str, str | None]:
    async with dn._session() as s:
        r = (await s.execute(text("SELECT container_name, volume_name FROM mpd_rooms WHERE room_id = :r"),
                             {"r": room})).first()
    return str(r[0]), (str(r[1]) if r[1] else None)


async def _cleanup() -> None:
    async with dn._session() as s:
        await s.execute(text("DELETE FROM mpd_rooms WHERE room_id IN ('kitchen', 'garage', "
                             "'kitchen-1a2b3c4d')"))


def _dead_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def warmed(monkeypatch) -> list:
    from domovoi import mpd_provisioner

    seen: list = []
    monkeypatch.setattr(mpd_provisioner, "schedule_warm_retry", lambda rooms: seen.append(list(rooms)))
    return seen


async def _new_identity(monkeypatch, tmp_path, containers, **docker_kw) -> tuple[_Docker, list[str], Path, str]:
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True, exist_ok=True)
    sfx = await dn.load(file=f)
    old = f"domovoi-mpd-kitchen-{sfx}"
    await _room(old)
    stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
    docker = _Docker({k.format(sfx=sfx): {"volume": v["volume"].format(sfx=sfx), "labels": {
        kk: vv.format(sfx=sfx, stamp=stamp, home_dir=home_dir) for kk, vv in v["labels"].items()}}
        for k, v in containers.items()}, **docker_kw)
    monkeypatch.setattr(dn, "_docker", docker)
    dn.reset_for_tests()
    lines: list[str] = []
    rc = await dn.new_identity_cli(["new-identity", "--yes"], file=f, port=_dead_port(),
                                   out=lines.append)
    assert rc == 0, lines
    return docker, lines, f, sfx


OURS = {"domovoi-mpd-kitchen-{sfx}": {"labels": {dn.HOUSE_LABEL: "{sfx}", dn.HOME_LABEL: "{stamp}",
                                                 dn.HOME_DIR_LABEL: "{home_dir}"},
                                      "volume": "domovoi-mpd-kitchen-data-{sfx}"}}


@requires_db
async def test_this_houses_room_moves_to_a_copy_of_its_volume(db_session, monkeypatch, tmp_path) -> None:
    """BLOCKER 1: the room's data is COPIED into a new volume for the new
    suffix; the old volume stays, untouched, for the other copy."""
    try:
        docker, lines, _, old_sfx = await _new_identity(monkeypatch, tmp_path, OURS)
        new_sfx = dn.suffix()
        old_vol, new_vol = f"domovoi-mpd-kitchen-data-{old_sfx}", f"domovoi-mpd-kitchen-data-{new_sfx}"
        assert await _row() == (f"domovoi-mpd-kitchen-{new_sfx}", new_vol)
        assert docker.volumes[new_vol] == f"data of {old_vol}"          # the data came along
        assert docker.volumes[old_vol] == f"data of {old_vol}"          # the old one untouched
        assert not [c for c in docker.calls if c[:2] == ("volume", "rm")]
        create = next(c for c in docker.calls if c[:2] == ("volume", "create"))
        assert f"org.domovoi.house={new_sfx}" in create                 # labelled for the new suffix
        # The player was stopped before the copy, removed after it.
        order = [c[0] if c[0] != "run" else "copy" for c in docker.calls if c[0] in ("stop", "run", "rm")]
        assert order == ["stop", "copy", "rm"] and not docker.containers
        assert any("copied into a new volume" in line for line in lines)
        from domovoi import mpd_provisioner

        assert mpd_provisioner._volume_name("kitchen", f"domovoi-mpd-kitchen-{new_sfx}") == new_vol
    finally:
        await _cleanup()


@requires_db
async def test_a_failed_copy_leaves_no_room_on_an_empty_volume(db_session, monkeypatch, tmp_path,
                                                               warmed) -> None:
    try:
        docker, lines, f, old_sfx = await _new_identity(monkeypatch, tmp_path, OURS, copy_fails=True)
        new_sfx = dn.suffix()
        assert await _row() == (f"domovoi-mpd-kitchen-{new_sfx}", None)  # not switched
        assert f"domovoi-mpd-kitchen-{old_sfx}" in docker.containers     # stopped, not removed
        assert any("couldn't be copied" in line and "stays off" in line for line in lines)
        # The next start: the copy fails again, so the room is HELD.
        dn.reset_for_tests()
        await dn.load(file=f)
        found = await dn.settle_room_players()
        current = f"domovoi-mpd-kitchen-{new_sfx}"
        assert found["held"] == [("kitchen", current)] and current in dn.held_containers()
        assert any(t == "err" and "waits" in w and "docker rm" not in w for t, w in dn.problems())
        from domovoi import mpd_provisioner

        with pytest.raises(RuntimeError, match="held back"):            # no empty player meanwhile
            await mpd_provisioner._create_container(
                name=current, image="i", control_port=6900, http_port=8300,
                music_dir=str(tmp_path), volume_name="v")
        # Docker recovers: the retry copies, records, releases and warms it.
        docker.copy_fails = False
        await dn.settle_room_players()
        assert await _row() == (current, f"domovoi-mpd-kitchen-data-{new_sfx}")
        assert not dn.held_containers() and warmed and warmed[-1][0][0] == "kitchen"
        assert f"domovoi-mpd-kitchen-{old_sfx}" not in docker.containers
    finally:
        await _cleanup()


@requires_db
async def test_another_copys_old_player_is_left_alone(db_session, monkeypatch, tmp_path) -> None:
    try:
        docker, lines, _, _ = await _new_identity(monkeypatch, tmp_path, {
            "domovoi-mpd-kitchen-{sfx}": {"labels": {dn.HOUSE_LABEL: "{sfx}", dn.HOME_LABEL: "cd" * 6,
                                                     dn.HOME_DIR_LABEL: "/home/sam/.domovoi"},
                                          "volume": "theirs"}})
        assert len(docker.containers) == 1                        # untouched
        assert not [c for c in docker.calls if c[0] in ("stop", "rm", "rename", "run")]
        assert (await _row())[1] is None                           # never their volume
        assert any("belongs to another copy" in line for line in lines)
    finally:
        await _cleanup()


@requires_db
async def test_an_unclear_old_player_is_left_alone_and_said_on_health(db_session, monkeypatch,
                                                                      tmp_path) -> None:
    try:
        docker, lines, f, _ = await _new_identity(monkeypatch, tmp_path, {
            "domovoi-mpd-kitchen-{sfx}": {"labels": {dn.HOUSE_LABEL: "{sfx}"},   # no stamp
                                          "volume": "v"}})
        assert len(docker.containers) == 1
        assert any("can't tell whose" in line for line in lines)
        dn.reset_for_tests()
        await dn.load(file=f)
        found = await dn.settle_room_players()
        old = next(iter(docker.containers))
        assert found["unclear"] == [("kitchen", old)] and old in docker.containers
        line = dict(dn._STATE.room_problems)["kitchen"]
        assert f"docker rm -f {old}" in line and "can't tell whose" in line
        assert ("warn", line) in dn.problems()
    finally:
        await _cleanup()


@requires_db
async def test_the_boot_settles_an_own_old_player_the_command_couldnt(db_session, monkeypatch,
                                                                      tmp_path) -> None:
    """Docker was down when new-identity ran: the next boot copies and
    records; a current player an earlier failed step made on the empty
    volume is made again on the recorded one (BLOCKER 2)."""
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        old_sfx = await dn.load(file=f)
        stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
        await _room(f"domovoi-mpd-kitchen-{old_sfx}")
        new_sfx = await dn.reidentify(file=f, former=old_sfx)
        current = f"domovoi-mpd-kitchen-{new_sfx}"
        new_vol = f"domovoi-mpd-kitchen-data-{new_sfx}"
        docker = _Docker({
            f"domovoi-mpd-kitchen-{old_sfx}": {"labels": _labels(old_sfx, stamp, home_dir),
                                               "volume": "vol-old"},
            # the earlier boot's player, made on the new, EMPTY volume
            current: {"labels": _labels(new_sfx, stamp, home_dir), "volume": new_vol},
        }, volumes={new_vol: ""})
        monkeypatch.setattr(dn, "_docker", docker)
        found = await dn.settle_room_players()
        assert found["ours"] == [("kitchen", f"domovoi-mpd-kitchen-{old_sfx}")]
        assert not docker.containers                               # both gone: made again on start
        assert docker.volumes[new_vol] == "data of vol-old"        # the data, copied
        assert docker.volumes["vol-old"] == "data of vol-old"
        assert await _row() == (current, new_vol)
        assert not dn.held_containers()
    finally:
        await _cleanup()


@requires_db
async def test_one_rooms_docker_error_holds_only_that_room(db_session, monkeypatch, tmp_path) -> None:
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        old_sfx = await dn.load(file=f)
        stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
        await _room(f"domovoi-mpd-kitchen-{old_sfx}")
        await _room(f"domovoi-mpd-garage-{old_sfx}", room="garage", ctrl=6901, http=8301)
        new_sfx = await dn.reidentify(file=f, former=old_sfx)
        docker = _Docker({
            f"domovoi-mpd-kitchen-{old_sfx}": {"labels": _labels(old_sfx, stamp, home_dir), "volume": "k"},
            f"domovoi-mpd-garage-{old_sfx}": {"labels": _labels(old_sfx, stamp, home_dir), "volume": "g"},
        }, inspect_fails={f"domovoi-mpd-garage-{old_sfx}"})
        monkeypatch.setattr(dn, "_docker", docker)
        found = await dn.settle_room_players()
        assert found["held"] == [("garage", f"domovoi-mpd-garage-{new_sfx}")]
        assert await _row() == (f"domovoi-mpd-kitchen-{new_sfx}", f"domovoi-mpd-kitchen-data-{new_sfx}")
        assert dn.held_containers() == {f"domovoi-mpd-garage-{new_sfx}"}
    finally:
        await _cleanup()


def test_a_rooms_older_players_are_matched_exactly() -> None:
    bare = "domovoi-mpd-kitchen"
    names = ["domovoi-mpd-kitchen", "domovoi-mpd-kitchen-1a2b3c4d", "domovoi-mpd-kitchen-1a2b3c4d-9f8e7d6c",
             "domovoi-mpd-kitchenette", "domovoi-mpd-kitchen-5e6f7a8b", "domovoi-mpd-kitchen-old"]
    others = {bare, "domovoi-mpd-kitchen-1a2b3c4d"}                 # a room "kitchen-1a2b3c4d"
    assert dn._room_olds(names, bare, "domovoi-mpd-kitchen-5e6f7a8b", others) == ["domovoi-mpd-kitchen"]
    assert dn._room_olds(names, bare, "domovoi-mpd-kitchen-5e6f7a8b", {bare}) == [
        "domovoi-mpd-kitchen", "domovoi-mpd-kitchen-1a2b3c4d"]


@requires_db
async def test_a_stray_player_of_another_suffix_never_overwrites_a_rooms_volume(db_session, monkeypatch,
                                                                                 tmp_path) -> None:
    """An older player stamped ours but NOT of the former suffix, while the
    room's volume already exists: removed, nothing copied over the data."""
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        sfx = await dn.load(file=f)
        stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
        await _room(f"domovoi-mpd-kitchen-{sfx}")
        room_vol = f"domovoi-mpd-kitchen-data-{sfx}"
        docker = _Docker({"domovoi-mpd-kitchen-0badc0de": {"labels": _labels("0badc0de", stamp, home_dir),
                                                           "volume": "stray"}},
                         volumes={room_vol: "the room's own data"})
        monkeypatch.setattr(dn, "_docker", docker)
        await dn.settle_room_players()
        assert docker.volumes[room_vol] == "the room's own data"
        assert not [c for c in docker.calls if c[0] == "run"]
        # Neither guessed nor recorded: the room is held, the stray left as it is.
        assert "domovoi-mpd-kitchen-0badc0de" in docker.containers
        assert (await _row())[1] is None and "kitchen" in dn._STATE.room_holds
    finally:
        await _cleanup()


@requires_db
async def test_retiring_a_room_forgets_its_volume_and_port_line(db_session, monkeypatch) -> None:
    from domovoi import mpd_provisioner as mp

    try:
        await _room("domovoi-mpd-kitchen")
        mp.note_volume("kitchen", "kept-volume")
        mp._port_problems["domovoi-mpd-kitchen"] = "a stale line"

        async def run(*args, timeout=60.0):
            return 1, "", "Error: No such object"

        monkeypatch.setattr(mp, "_run_docker", run)
        await mp.remove_room("kitchen")
        assert "kitchen" not in mp._room_volumes and mp.port_problems() == []
    finally:
        await _cleanup()


# ─── the room's ports: never a player running without them ──────────────

class _MpdDocker:
    def __init__(self, *, run_fails: bool = False, portless: bool = False) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.run_fails, self.portless = run_fails, portless

    async def __call__(self, *args, timeout=60.0):
        self.calls.append(args)
        if args[0] == "run" and args[1] == "-d" and self.run_fails:
            return 125, "", ("docker: Error response from daemon: driver failed programming external "
                             "connectivity: Bind for 127.0.0.1:6900 failed: port is already allocated")
        if args[0] == "inspect":
            ports = ({"6600/tcp": [], "8001/tcp": []} if self.portless else
                     {"6600/tcp": [{"HostIp": "127.0.0.1", "HostPort": "6900"}],
                      "8001/tcp": [{"HostIp": "", "HostPort": "8300"}]})
            return 0, json.dumps(ports), ""
        return 0, "id\n", ""


def _mpd(monkeypatch, docker) -> Any:
    from domovoi import mpd_provisioner as mp

    monkeypatch.setattr(mp, "_run_docker", docker)
    monkeypatch.setattr(mp, "run_user", lambda: "1000:1000")
    monkeypatch.setattr(mp, "run_groups", lambda: [])
    monkeypatch.setattr(mp, "_nested_mountpoints", lambda music_dir: [])
    return mp


async def test_a_port_already_allocated_leaves_no_half_made_player(monkeypatch, tmp_path) -> None:
    docker = _MpdDocker(run_fails=True)
    mp = _mpd(monkeypatch, docker)
    with pytest.raises(RuntimeError, match="port is already allocated"):
        await mp._create_container(name="domovoi-mpd-kitchen-x", image="i", control_port=6900,
                                   http_port=8300, music_dir=str(tmp_path), volume_name="v")
    # The container Docker made but couldn't start is removed: nothing can
    # start it later without its ports.
    assert ("rm", "-f", "--", "domovoi-mpd-kitchen-x") in docker.calls
    assert any("127.0.0.1:6900 is already taken" in t for t in mp.port_problems())
    dn.set_for_tests(HOUSE_A)
    assert any(t == "err" and "6900" in w for t, w in dn.problems())


async def test_a_player_that_started_without_its_ports_is_stopped_and_said(monkeypatch) -> None:
    docker = _MpdDocker(portless=True)
    mp = _mpd(monkeypatch, docker)
    with pytest.raises(RuntimeError, match="without its ports"):
        await mp._start_container("domovoi-mpd-kitchen-x")
    assert ("stop", "-t", "10", "--", "domovoi-mpd-kitchen-x") in docker.calls
    assert any("started without its ports" in t for t in mp.port_problems())


async def test_a_player_with_its_ports_clears_the_line(monkeypatch) -> None:
    mp = _mpd(monkeypatch, _MpdDocker())
    mp._port_problems["domovoi-mpd-kitchen-x"] = "old line"
    await mp._start_container("domovoi-mpd-kitchen-x")
    assert mp.port_problems() == []


# ─── (3) end of input at the prompt is no terminal ───────────────────────

class _NulTty:
    """Windows' NUL: says it is a terminal, then gives end of input."""

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        return ""


@requires_db
async def test_end_of_input_at_the_prompt_refuses_with_2(db_session, monkeypatch, tmp_path) -> None:
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    before = await dn.load(file=f)
    dn.reset_for_tests()
    monkeypatch.setattr(dn, "_docker", _Docker({}))
    lines: list[str] = []
    rc = await dn.new_identity_cli(["new-identity"], file=f, port=_dead_port(), stdin=_NulTty(),
                                   out=lines.append)
    assert rc == 2 and "no terminal" in lines[-1]
    assert dn.suffix() == before


class _AnswerTty:
    def __init__(self, answer: str) -> None:
        self.answer = answer

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        return self.answer


@requires_db
async def test_release_room_asks_before_it_reads_an_answer(db_session, monkeypatch, tmp_path) -> None:
    """A real terminal sees the question, not a silent wait (DKR-12)."""
    try:
        _, _, _, _, f = await _split_with_failed_copy(monkeypatch, tmp_path)
        lines: list[str] = []
        rc = await dn.release_room_cli(["release-room", "kitchen"], port=_dead_port(),
                                       stdin=_AnswerTty("no\n"), out=lines.append, file=f)
        assert rc == 1 and "Type yes to go on: " in lines and "nothing was changed" in lines[-1]
        lines.clear()
        rc = await dn.release_room_cli(["release-room", "kitchen"], port=_dead_port(),
                                       stdin=_NulTty(), out=lines.append, file=f)
        assert rc == 2 and "no terminal" in lines[-1]
    finally:
        await _cleanup()


# ─── the review's fixes: normal houses untouched, the hold first ────────

@requires_db
async def test_a_normal_room_is_never_held_by_a_docker_hiccup(db_session, monkeypatch, tmp_path,
                                                              warmed) -> None:
    """The owner's house: bare players, never a new identity. A Docker error
    while looking holds nothing and says nothing; the warm goes on."""
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        await dn.load(file=f)
        await _room("domovoi-mpd-kitchen")                       # a bare, upgraded room

        async def names_down(filters):
            raise dn.DockerUnavailable("Cannot connect to the Docker daemon")

        found = await dn.settle_room_players(list_names=names_down)
        assert found["held"] == [] and not dn.held_containers() and dn.problems() == []
        # Another house's player of a same-named room that can't be inspected:
        # still nothing held, nothing said.
        docker = _Docker({"domovoi-mpd-kitchen-9f8e7d6c": {"labels": _labels("9f8e7d6c"), "volume": "x"}},
                         inspect_fails={"domovoi-mpd-kitchen-9f8e7d6c"})
        monkeypatch.setattr(dn, "_docker", docker)
        found = await dn.settle_room_players()
        assert found["held"] == [] and not dn.held_containers() and dn.problems() == []
        # And the room's own current player was never looked at.
        assert not [c for c in docker.calls if c[0] == "inspect" and c[-1] == "domovoi-mpd-kitchen"]
    finally:
        await _cleanup()


@requires_db
async def test_an_ensure_room_during_the_copy_is_refused(db_session, monkeypatch, tmp_path) -> None:
    """The room is held BEFORE anything is stopped or copied."""
    from domovoi import mpd_provisioner as mp

    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        old_sfx = await dn.load(file=f)
        stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
        await _room(f"domovoi-mpd-kitchen-{old_sfx}")
        new_sfx = await dn.reidentify(file=f, former=old_sfx)
        current = f"domovoi-mpd-kitchen-{new_sfx}"
        docker = _Docker({f"domovoi-mpd-kitchen-{old_sfx}": {
            "labels": _labels(old_sfx, stamp, home_dir), "volume": "vol-old"}})
        monkeypatch.setattr(dn, "_docker", docker)
        during: list[str] = []

        async def slow_copy(src, target, *, house):
            try:
                await mp._create_container(name=current, image="i", control_port=6900, http_port=8300,
                                           music_dir=str(tmp_path), volume_name=target)
            except RuntimeError as e:
                during.append(str(e))
            docker.volumes[target] = docker.volumes[src]

        await dn.settle_room_players(copy=slow_copy)
        assert during and "held back" in during[0]
        assert not dn.held_containers() and (await _row())[1] == f"domovoi-mpd-kitchen-data-{new_sfx}"
    finally:
        await _cleanup()


@requires_db
async def test_a_partial_target_without_the_former_suffix_is_held_not_recorded(db_session, monkeypatch,
                                                                                tmp_path) -> None:
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        sfx = await dn.load(file=f)
        stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
        await _room(f"domovoi-mpd-kitchen-{sfx}")
        room_vol = f"domovoi-mpd-kitchen-data-{sfx}"
        docker = _Docker({"domovoi-mpd-kitchen-0badc0de": {
            "labels": {dn.HOME_LABEL: stamp, dn.HOME_DIR_LABEL: home_dir},   # no house label at all
            "volume": "stray"}}, volumes={room_vol: "half a copy"})
        monkeypatch.setattr(dn, "_docker", docker)
        found = await dn.settle_room_players()
        assert found["held"] == [("kitchen", f"domovoi-mpd-kitchen-{sfx}")]
        assert (await _row())[1] is None and "domovoi-mpd-kitchen-0badc0de" in docker.containers
        line = dn._STATE.room_holds["kitchen"]
        assert "docker run --rm" in line and "docker rm" not in line
    finally:
        await _cleanup()


@requires_db
async def test_an_older_player_started_again_during_the_copy_discards_it(db_session, monkeypatch,
                                                                         tmp_path) -> None:
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        old_sfx = await dn.load(file=f)
        stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
        await _room(f"domovoi-mpd-kitchen-{old_sfx}")
        new_sfx = await dn.reidentify(file=f, former=old_sfx)
        old = f"domovoi-mpd-kitchen-{old_sfx}"
        docker = _Docker({old: {"labels": _labels(old_sfx, stamp, home_dir), "volume": "vol-old"}})
        monkeypatch.setattr(dn, "_docker", docker)

        async def copy_while_restarted(src, target, *, house):
            docker.volumes[target] = docker.volumes[src]
            docker.containers[old]["running"] = True                 # the other copy's core
            docker.containers[old]["started_at"] = "2099-01-01T00:00:00Z"

        found = await dn.settle_room_players(copy=copy_while_restarted)
        target = f"domovoi-mpd-kitchen-data-{new_sfx}"
        assert found["held"] and target not in docker.volumes        # discarded
        assert (await _row())[1] is None and old in docker.containers
        # The next pass doesn't fight it: it runs, started after the split.
        stops = len([c for c in docker.calls if c[0] == "stop"])
        await dn.settle_room_players(copy=copy_while_restarted)
        assert len([c for c in docker.calls if c[0] == "stop"]) == stops
        assert "other copy of this house may be using it" in dn._STATE.room_holds["kitchen"]
    finally:
        await _cleanup()


async def test_a_copy_that_times_out_is_removed_before_any_retry(monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []

    async def docker(*args, timeout=20.0):
        calls.append(args)
        if args[0] == "run":
            raise dn.DockerUnavailable("docker run took longer than 600 s")
        return 0, "", ""

    monkeypatch.setattr(dn, "_docker", docker)
    with pytest.raises(dn.DockerUnavailable):
        await dn.copy_volume("old", "new", house=SFX_A, image="img")
    run = next(c for c in calls if c[0] == "run")
    name = run[run.index("--name") + 1]
    assert ("rm", "-f", "--", name) in calls and calls.index(("rm", "-f", "--", name)) > calls.index(run)


# ─── a held room stays held until its data is recorded ───────────────────

async def _split_with_failed_copy(monkeypatch, tmp_path):
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True, exist_ok=True)
    old_sfx = await dn.load(file=f)
    stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
    await _room(f"domovoi-mpd-kitchen-{old_sfx}")
    new_sfx = await dn.reidentify(file=f, former=old_sfx)
    old = f"domovoi-mpd-kitchen-{old_sfx}"
    docker = _Docker({old: {"labels": _labels(old_sfx, stamp, home_dir), "volume": "vol-old"}},
                     copy_fails=True)
    monkeypatch.setattr(dn, "_docker", docker)
    found = await dn.settle_room_players()
    assert found["held"]
    return docker, old, f"domovoi-mpd-kitchen-{new_sfx}", f"domovoi-mpd-kitchen-data-{new_sfx}", f


@requires_db
async def test_a_held_room_whose_older_player_vanished_stays_held_then_copies(db_session, monkeypatch,
                                                                               tmp_path, warmed) -> None:
    try:
        docker, old, current, target, _ = await _split_with_failed_copy(monkeypatch, tmp_path)
        del docker.containers[old]                                  # removed by hand
        await dn.settle_room_players()
        assert current in dn.held_containers() and (await _row())[1] is None   # NOT released
        docker.copy_fails = False                                   # the source volume is the data
        await dn.settle_room_players()
        assert await _row() == (current, target) and docker.volumes[target] == "data of vol-old"
        assert not dn.held_containers() and warmed
    finally:
        await _cleanup()


@requires_db
async def test_a_held_room_whose_data_is_gone_waits_for_an_admin(db_session, monkeypatch, tmp_path) -> None:
    try:
        docker, old, current, target, f = await _split_with_failed_copy(monkeypatch, tmp_path)
        del docker.containers[old]
        del docker.volumes["vol-old"]                               # the other copy removed it
        await dn.settle_room_players()
        line = dn._STATE.room_holds["kitchen"]
        assert current in dn.held_containers() and "vol-old" in line and "release-room kitchen" in line
        assert "docker rm" not in line
        # Across a restart: still pending (kept in the identity file).
        dn.write_identity_file((), path=f)
        assert "pending_room vol-old kitchen" in f.read_text(encoding="utf-8")
        # The admin's word releases it onto the volume its name gives.
        lines: list[str] = []
        rc = await dn.release_room_cli(["release-room", "kitchen", "--yes"], port=_dead_port(),
                                       out=lines.append, file=f)
        assert rc == 0 and await _row() == (current, target)
        assert "pending_room" not in f.read_text(encoding="utf-8")
    finally:
        await _cleanup()


@requires_db
async def test_an_unknown_former_time_never_stops_a_running_older_player(db_session, monkeypatch,
                                                                         tmp_path) -> None:
    """An earlier build wrote former_at 0: unknown, so a running older player
    may be the other copy's: held, never stopped."""
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        old_sfx = await dn.load(file=f)
        stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
        await _room(f"domovoi-mpd-kitchen-{old_sfx}")
        await dn.reidentify(file=f, former=old_sfx)
        text_ = f.read_text(encoding="utf-8")
        f.write_text("\n".join(line if not line.startswith("former_at") else "former_at 0"
                               for line in text_.splitlines()) + "\n", encoding="utf-8")
        dn.reset_for_tests()
        await dn.load(file=f)
        assert dn._STATE.former_suffix == old_sfx and not dn._STATE.former_at
        old = f"domovoi-mpd-kitchen-{old_sfx}"
        docker = _Docker({old: {"labels": _labels(old_sfx, stamp, home_dir), "volume": "vol-old",
                                "running": True, "started_at": "2020-01-01T00:00:00Z"}})
        monkeypatch.setattr(dn, "_docker", docker)
        found = await dn.settle_room_players()
        assert found["held"] and not [c for c in docker.calls if c[0] in ("stop", "rm", "run")]
        assert "may be using it" in dn._STATE.room_holds["kitchen"]
    finally:
        await _cleanup()


async def test_a_hold_taken_while_a_player_is_being_made_stops_it_before_docker_run(monkeypatch,
                                                                                    tmp_path) -> None:
    from domovoi import mpd_provisioner as mp

    calls: list[tuple[str, ...]] = []

    async def run(*args, timeout=60.0):
        calls.append(args)
        return 0, "id\n", ""

    async def own_volume(image, volume_name, user):
        dn._hold("kitchen", "domovoi-mpd-kitchen-x", "being moved", say=False)   # the settle step

    monkeypatch.setattr(mp, "_run_docker", run)
    monkeypatch.setattr(mp, "_own_data_volume", own_volume)
    monkeypatch.setattr(mp, "run_user", lambda: "1000:1000")
    monkeypatch.setattr(mp, "run_groups", lambda: [])
    monkeypatch.setattr(mp, "_nested_mountpoints", lambda music_dir: [])
    with pytest.raises(RuntimeError, match="held back"):
        await mp._create_container(name="domovoi-mpd-kitchen-x", image="i", control_port=6900,
                                   http_port=8300, music_dir=str(tmp_path), volume_name="v")
    assert not [c for c in calls if c[:2] == ("run", "-d")]
