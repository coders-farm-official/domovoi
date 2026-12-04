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
    by name with labels and a volume; records stops and removals."""

    def __init__(self, containers: dict[str, dict[str, Any]]) -> None:
        self.containers = containers
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, *args, timeout=20.0):
        self.calls.append(args)
        if args[0] == "inspect":
            name = args[-1]
            c = self.containers.get(name)
            if c is None:
                return 1, "", "Error: No such object: " + name
            mounts = [{"Type": "volume", "Name": c["volume"], "Destination": "/var/lib/mpd"}]
            return 0, json.dumps(c["labels"]) + "|" + json.dumps(mounts), ""
        if args[0] == "ps":
            f = args[args.index("--filter") + 1]
            prefix = f.split("^/?", 1)[1].replace("\\", "")
            return 0, "\n".join(n for n in self.containers if n.startswith(prefix)), ""
        if args[0] == "rm":
            self.containers.pop(args[-1], None)
        return 0, "", ""


def _labels(house: str, stamp: str | None = None, home_dir: str | None = None) -> dict[str, str]:
    out = {dn.HOUSE_LABEL: house}
    if stamp:
        out[dn.HOME_LABEL] = stamp
    if home_dir:
        out[dn.HOME_DIR_LABEL] = home_dir
    return out


async def _room(name: str, room: str = "kitchen") -> None:
    async with dn._session() as s:
        await s.execute(text("DELETE FROM mpd_rooms WHERE room_id = :r"), {"r": room})
        await s.execute(text("INSERT INTO mpd_rooms (room_id, control_port, http_port, container_name) "
                             "VALUES (:r, 6900, 8300, :n)"), {"r": room, "n": name})


async def _row(room: str = "kitchen") -> tuple[str, str | None]:
    async with dn._session() as s:
        r = (await s.execute(text("SELECT container_name, volume_name FROM mpd_rooms WHERE room_id = :r"),
                             {"r": room})).first()
    return str(r[0]), (str(r[1]) if r[1] else None)


async def _cleanup() -> None:
    async with dn._session() as s:
        await s.execute(text("DELETE FROM mpd_rooms WHERE room_id IN ('kitchen', 'garage')"))


def _dead_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def _new_identity(monkeypatch, tmp_path, containers) -> tuple[_Docker, list[str], Path]:
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True, exist_ok=True)
    sfx = await dn.load(file=f)
    old = f"domovoi-mpd-kitchen-{sfx}"
    await _room(old)
    stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
    docker = _Docker({k.format(sfx=sfx): {**v, "labels": {
        kk: vv.format(sfx=sfx, stamp=stamp, home_dir=home_dir) for kk, vv in v["labels"].items()}}
        for k, v in containers.items()})
    monkeypatch.setattr(dn, "_docker", docker)
    dn.reset_for_tests()
    lines: list[str] = []
    rc = await dn.new_identity_cli(["new-identity", "--yes"], file=f, port=_dead_port(),
                                   out=lines.append)
    assert rc == 0, lines
    return docker, lines, f


@requires_db
async def test_this_houses_own_old_player_is_removed_and_its_volume_kept(db_session, monkeypatch,
                                                                         tmp_path) -> None:
    try:
        docker, lines, _ = await _new_identity(monkeypatch, tmp_path, {
            "domovoi-mpd-kitchen-{sfx}": {"labels": {dn.HOUSE_LABEL: "{sfx}", dn.HOME_LABEL: "{stamp}",
                                                     dn.HOME_DIR_LABEL: "{home_dir}"},
                                          "volume": "domovoi-mpd-kitchen-data-OLD"}})
        new_name, volume = await _row()
        assert new_name == f"domovoi-mpd-kitchen-{dn.suffix()}"
        assert volume == "domovoi-mpd-kitchen-data-OLD"           # the room keeps its queue
        # Stopped and removed NOW: its ports are free for the new player.
        assert [c[0] for c in docker.calls if c[0] in ("stop", "rm")] == ["stop", "rm"]
        assert not docker.containers
        assert any("this house's: stopped and removed now" in line for line in lines)
        from domovoi import mpd_provisioner

        assert mpd_provisioner._volume_name("kitchen", new_name) == "domovoi-mpd-kitchen-data-OLD"
    finally:
        await _cleanup()


@requires_db
async def test_another_copys_old_player_is_left_alone(db_session, monkeypatch, tmp_path) -> None:
    try:
        docker, lines, _ = await _new_identity(monkeypatch, tmp_path, {
            "domovoi-mpd-kitchen-{sfx}": {"labels": {dn.HOUSE_LABEL: "{sfx}", dn.HOME_LABEL: "cd" * 6,
                                                     dn.HOME_DIR_LABEL: "/home/sam/.domovoi"},
                                          "volume": "theirs"}})
        assert len(docker.containers) == 1                        # untouched
        assert not [c for c in docker.calls if c[0] in ("stop", "rm", "rename")]
        assert (await _row())[1] is None                           # never their volume
        assert any("belongs to another copy" in line for line in lines)
    finally:
        await _cleanup()


@requires_db
async def test_an_unclear_old_player_is_left_alone_and_said_on_health(db_session, monkeypatch,
                                                                      tmp_path) -> None:
    try:
        docker, lines, f = await _new_identity(monkeypatch, tmp_path, {
            "domovoi-mpd-kitchen-{sfx}": {"labels": {dn.HOUSE_LABEL: "{sfx}"},   # no stamp
                                          "volume": "v"}})
        assert len(docker.containers) == 1
        assert any("can't tell whose" in line for line in lines)
        # The next boot: still left alone, and an exact line on Health.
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
async def test_the_boot_removes_an_own_old_player_the_command_couldnt(db_session, monkeypatch,
                                                                      tmp_path) -> None:
    """Docker was down when new-identity ran: the next boot does it."""
    f = tmp_path / "alex" / ".domovoi" / dn.IDENTITY_FILE_NAME
    f.parent.mkdir(parents=True)
    try:
        old_sfx = await dn.load(file=f)
        stamp, home_dir = dn._STATE.home, dn._STATE.home_dir
        await _room(f"domovoi-mpd-kitchen-{old_sfx}")
        new_sfx = await dn.reidentify(file=f, former=old_sfx)
        docker = _Docker({f"domovoi-mpd-kitchen-{old_sfx}": {
            "labels": _labels(old_sfx, stamp, home_dir), "volume": "vol-old"}})
        monkeypatch.setattr(dn, "_docker", docker)
        found = await dn.settle_room_players()
        assert found["ours"] == [("kitchen", f"domovoi-mpd-kitchen-{old_sfx}")]
        assert not docker.containers and (await _row()) == (f"domovoi-mpd-kitchen-{new_sfx}", "vol-old")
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
