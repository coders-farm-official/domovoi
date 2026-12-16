"""An unresolved copy creates nothing (Testing's DKR-4 re-run), and a moved
data folder remakes Friend Houses' Tor (domovoi/docker_names.py).

While a restored copy of a house is still on the original's identity and
the copy question is open (the home stamp check couldn't tell, or Friend
Houses' check found another house's files AND one it can't place), the
original retired a room and the copy made that room's player again, under
the original's name, within seconds, for a music command. Now no path makes
a room player then (the warm, a music command's heal, the warm's retry, a
cached room's ensure), Friend Houses makes, starts or removes nothing, and
Health says which player wasn't made and what to do. A clean house, a
legacy house and a lone unreadable Friend Houses mount create as before.

Docker and the database are fakes throughout."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from domovoi import docker_names as dn
from domovoi import house_check
from domovoi import mpd_provisioner as mp
from domovoi.clients import mpd as mpd_module
from domovoi.tests.test_docker_names_ownership import (
    NAME,
    NEW_MUSIC,
    OPAQUE,
    SFX_A,
    _ambiguous,
    _db,
    _Docker,
    _fh,
    _house_c,
)

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"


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
    monkeypatch.setattr(mpd_module, "_room_ports", {})

    async def after(room_id, port):
        return None

    async def unfrozen():
        return None

    async def answers(*a, **k):
        return True

    monkeypatch.setattr(mp, "_after_start", after)
    monkeypatch.setattr(mp, "frozen_by", unfrozen)
    monkeypatch.setattr(mp, "_wait_for_mpd", answers)
    yield
    mp.forget_container_names()        # the rooms these tests named (office) never leak
    task = mp._warm_retry_task
    if task is not None and not task.done():
        task.cancel()
    from domovoi.container_guard import holds

    holds.clear()                      # a room held by one test hides its player from the guard in the next
    dn.reset_for_tests()
    mp.reset_self_heal()
    mp._port_problems.clear()


def _made(docker) -> list[tuple[str, ...]]:
    return [c for c in docker.calls if c[0] == "run" or c[:2] == ("volume", "create")]


async def _create(name: str = NAME) -> None:
    await mp._create_container(name=name, image="i", control_port=6650, http_port=8050,
                               music_dir=NEW_MUSIC, volume_name="v")


async def _doubt(tmp_path) -> None:
    """Friend Houses' check: another house's files and one it can't place."""
    _house_c(tmp_path)
    table = {f"domovoi-tor-{SFX_A}": ["/home/b/.domovoi/friend-houses"],
             f"domovoi-fh-listener-{SFX_A}": [OPAQUE]}
    assert await dn.check_copy(inspect=_fh(table), root=tmp_path / "c" / ".domovoi" / "friend-houses") is False
    assert dn.unresolved()


# ─── every room player is made in one place: _create_container ───────────

@pytest.mark.parametrize("how", ["home-stamp", "fh-doubt"])
async def test_an_unresolved_copy_makes_no_player_and_health_says_which(monkeypatch, tmp_path, how) -> None:
    if how == "home-stamp":
        await _ambiguous(tmp_path)
    else:
        await _doubt(tmp_path)
    docker = _Docker(monkeypatch)
    with pytest.raises(RuntimeError, match="not made"):
        await _create()
    assert docker.calls == [], "not even its volume is made or handed over"
    (line,) = mp.ownership_problems()
    assert line == mp.not_made_line(NAME, dn.create_refusal())
    assert "new-identity" in line and "LINUX_HOST.md" in line
    # An admin reads the line; everyone else and the voice get the fixed words.
    admin = await house_check.check_docker_names(admin=True)
    other = await house_check.check_docker_names(admin=False)
    assert NAME in admin.text
    for text in (other.text, other.say):
        assert NAME not in text and "/" not in text.replace("System → Health", "")


@pytest.mark.parametrize("house", ["clean", "legacy", "lone-unreadable-fh-mount"])
async def test_other_houses_make_missing_players_as_before(monkeypatch, tmp_path, house) -> None:
    if house == "clean":
        _house_c(tmp_path)
    elif house == "legacy":
        dn.set_for_tests(HOUSE_A, required=True)          # never stamped, never re-identified
    else:
        _house_c(tmp_path)
        await dn.check_copy(inspect=_fh({f"domovoi-tor-{SFX_A}": [OPAQUE]}),
                            root=tmp_path / "c" / ".domovoi" / "friend-houses")
        assert dn._STATE.copy_problem and not dn.unresolved()
    docker = _Docker(monkeypatch)
    await _create()
    assert [c for c in docker.calls if c[:2] == ("run", "-d")]
    assert mp.ownership_problems() == []


async def test_a_player_made_once_the_doubt_is_settled_clears_its_line(monkeypatch, tmp_path) -> None:
    await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch)
    with pytest.raises(RuntimeError):
        await _create()
    dn._STATE.home_problem = None                       # settled (the admin removed that player)
    await _create()
    assert mp.ownership_problems() == [] and NAME in docker.containers


# ─── each path that would make one ───────────────────────────────────────

async def test_a_music_command_s_heal_makes_no_player(monkeypatch, tmp_path) -> None:
    """The original retired the room; the copy's music command found it
    down: nothing is made under the original's name."""
    await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch)
    _Rooms(monkeypatch, ("office", 6651, 8051, f"domovoi-mpd-office-{SFX_A}"))   # the copy's own record
    mpd_module._room_ports["office"] = (6651, 8051)
    mp._note_container("office", f"domovoi-mpd-office-{SFX_A}")
    assert await mp.heal_room("office") is False
    assert _made(docker) == []
    assert any(f"domovoi-mpd-office-{SFX_A}" in t for t in mp.ownership_problems())


async def test_the_warm_makes_no_player_and_its_retry_neither(monkeypatch, tmp_path) -> None:
    await _ambiguous(tmp_path)
    room = ("office", 6651, 8051, f"domovoi-mpd-office-{SFX_A}")
    _db(monkeypatch, room)
    docker = _Docker(monkeypatch)
    scheduled: list = []
    monkeypatch.setattr(mp, "schedule_warm_retry", lambda rooms: scheduled.append(rooms))
    assert await mp.warm_known_rooms() == 0
    assert _made(docker) == [] and scheduled == [[room]]
    still = await mp.retry_warm([room], delays=(0.0,))
    assert still == ["office"] and _made(docker) == []


async def test_a_cached_room_s_ensure_makes_no_player(monkeypatch, tmp_path) -> None:
    await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch)
    mpd_module._room_ports["office"] = (6651, 8051)
    mp._note_container("office", f"domovoi-mpd-office-{SFX_A}")
    assert await mp.ensure_room("office") == (6651, 8051)
    assert _made(docker) == []


async def test_the_guard_s_start_never_makes_a_missing_player(monkeypatch, tmp_path) -> None:
    await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch)
    assert await mp.start_stopped_room("office", f"domovoi-mpd-office-{SFX_A}", why="t") == "missing"
    assert _made(docker) == [] and not [c for c in docker.calls if c[0] == "start"]


# ─── Friend Houses ───────────────────────────────────────────────────────

class _TorDocker:
    def __init__(self, labels: dict | None, image: str = "sha256:img") -> None:
        self.labels, self.image = labels, image
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, *args: str, timeout: float = 60.0, stdin: bytes | None = None):
        self.calls.append(args)
        if args[0] == "inspect":
            if self.labels is None:
                return 1, "", "No such object"
            if args[2] == "{{json .Config.Labels}}":
                return 0, json.dumps(self.labels), ""
            if "RestartPolicy" in args[2]:
                return 0, "no\n", ""
            if "fh-tor-layout" in args[2]:
                return 0, "2\n", ""
            return 0, self.image + "\n", ""
        return 0, "", ""


def _tor(monkeypatch, docker):
    from domovoi.friend_houses import tor_runtime as rt

    async def image():
        return "sha256:img"

    async def network():
        return None

    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(rt, "ensure_image", image)
    monkeypatch.setattr(rt, "ensure_network", network)
    return rt


async def test_an_unresolved_copy_s_friend_houses_only_stops(monkeypatch, tmp_path) -> None:
    # The owner's answer (2026-12-06), privacy first: nothing is made or
    # started, but the Tor is stopped even if it is the other copy's.
    await _ambiguous(tmp_path)
    docker = _TorDocker(labels=None)
    rt = _tor(monkeypatch, docker)
    with pytest.raises(rt.DockerFailed, match="can't tell yet"):
        await rt.start(data=tmp_path / "d", run=tmp_path / "r")
    assert docker.calls == []
    await rt.stop()
    assert [c[0] for c in docker.calls] == ["stop", "stop"]   # both Tors


def _adopt_declined() -> None:
    dn._STATE.decisions = {(dn.CORE, dn.FH_GROUP): (False, dn.FH_BASES)}


async def test_after_a_move_tor_is_made_again_for_the_new_folder(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    _adopt_declined()
    old_dir = str(tmp_path / "gone" / ".domovoi")
    moved = {dn.HOUSE_LABEL: SFX_A, dn.HOME_DIR_LABEL: old_dir,
             dn.HOME_LABEL: dn.home_stamp(old_dir, dn._STATE.home_salt)}
    docker = _TorDocker(labels=moved)
    rt = _tor(monkeypatch, docker)
    assert await rt.image_current() is False            # so the boot's "already running" starts it
    await rt.start(data=tmp_path / "c" / ".domovoi" / "friend-houses", run=tmp_path / "r")
    assert ("rm", "-f", f"domovoi-tor-{SFX_A}") in docker.calls
    run = [c for c in docker.calls if c[0] == "run"][0]
    assert f"{dn.HOME_LABEL}={dn._STATE.home}" in run


@pytest.mark.parametrize("case", ["today's stamp", "another folder's", "unstamped"])
async def test_tor_is_not_made_again_otherwise(monkeypatch, tmp_path, case) -> None:
    _house_c(tmp_path)
    _adopt_declined()
    labels = {dn.HOUSE_LABEL: SFX_A}
    if case == "today's stamp":
        labels.update({dn.HOME_LABEL: dn._STATE.home, dn.HOME_DIR_LABEL: dn._STATE.home_dir})
    elif case == "another folder's":
        labels.update({dn.HOME_LABEL: "a0" * 6, dn.HOME_DIR_LABEL: "/home/other/.domovoi"})
    docker = _TorDocker(labels=labels)
    rt = _tor(monkeypatch, docker)
    assert await rt.image_current() is True
    await rt.start(data=tmp_path / "d", run=tmp_path / "r")
    assert not [c for c in docker.calls if c[0] in ("rm", "run")]
    assert ("start", f"domovoi-tor-{SFX_A}") in docker.calls


async def test_the_moved_line_clears_once_tor_and_the_players_are_remade(tmp_path) -> None:
    """Every container stamped for the old folder, Friend Houses' included,
    keeps the soft line; it goes once none is left."""
    _house_c(tmp_path)
    old_dir = str(tmp_path / "gone" / ".domovoi")
    old = dn.home_stamp(old_dir, dn._STATE.home_salt)

    def rows(*names):
        async def look(sfx):
            return [(n, old, old_dir, time.time() - 3600) for n in names]
        return look

    assert await dn.check_home_copy(list_stamped=rows(NAME, f"domovoi-tor-{SFX_A}")) is False
    assert dn._STATE.move_note is not None
    assert await dn.recheck_move(list_stamped=rows(f"domovoi-tor-{SFX_A}")) is True   # Tor still old
    assert await dn.recheck_move(list_stamped=rows()) is False
    assert dn._STATE.move_note is None and dn.problems() == []


# ─── plugins: nothing named or labelled while the question is open ───────

async def test_a_plugin_names_and_labels_nothing_while_the_copy_question_is_open(tmp_path) -> None:
    from domovoi.plugins_runtime.loader import PluginContext

    await _ambiguous(tmp_path)
    ctx = PluginContext("romm", object())
    for call in (lambda: ctx.docker_name("domovoi-romm"), ctx.docker_labels, ctx.docker_volume_labels):
        with pytest.raises(dn.IdentityUnknown, match="can't tell yet"):
            call()
    # Settled: as before.
    dn._STATE.home_problem = None
    assert ctx.docker_name("domovoi-romm") == f"domovoi-romm-{SFX_A}"
    assert ctx.docker_labels()[dn.HOUSE_LABEL] == SFX_A


@pytest.mark.parametrize("house", ["clean", "lone-unreadable-fh-mount"])
async def test_a_plugin_names_as_before_otherwise(tmp_path, house) -> None:
    from domovoi.plugins_runtime.loader import PluginContext

    _house_c(tmp_path)
    if house != "clean":
        await dn.check_copy(inspect=_fh({f"domovoi-tor-{SFX_A}": [OPAQUE]}),
                            root=tmp_path / "c" / ".domovoi" / "friend-houses")
    ctx = PluginContext("romm", object())
    assert ctx.docker_name("domovoi-romm") == f"domovoi-romm-{SFX_A}"
    assert ctx.docker_volume_labels() == {dn.HOUSE_LABEL: SFX_A}


async def test_a_plugin_decoder_is_neither_removed_nor_made_while_open(monkeypatch, tmp_path) -> None:
    from domovoi.plugins_runtime import isolated

    await _doubt(tmp_path)
    removed: list[str] = []

    async def remove(name):
        removed.append(name)

    monkeypatch.setattr(isolated, "remove_container", remove)
    worker = isolated._Instance.__new__(isolated._Instance)
    worker.name = f"domovoi-plugin-decoder-romm-0-{SFX_A}"
    with pytest.raises(OSError, match="can't tell yet"):
        await isolated._Instance.start(worker, "sha256:img")
    assert removed == []


# ─── the home-stamp doubt: what to do, and a look every minute ───────────

async def test_the_doubt_line_says_what_to_do_and_that_friend_houses_waits(tmp_path) -> None:
    await _ambiguous(tmp_path)
    (line,) = [t for tone, t in dn.problems() if "can't tell whether" in t]
    assert "clears once that container is made again" not in line
    assert f"docker rm -f {NAME}" in line and "every minute" in line and "new-identity" in line
    assert line.endswith(dn.FH_WAITS)
    # Once, even with Friend Houses' own (lone) doubt beside it.
    dn._STATE.copy_problem = "Domovoi can't tell which house's files its container uses"
    assert sum(t.endswith(dn.FH_WAITS) for _, t in dn.problems()) == 1


async def test_the_minute_look_clears_the_doubt_once_the_container_is_removed(monkeypatch, tmp_path) -> None:
    a = await _ambiguous(tmp_path)
    assert dn._STATE.home_watch is not None                # looking again every minute

    async def still(sfx):
        return [(NAME, "a0" * 6, str(a), time.time() - 3600)]

    async def gone(sfx):
        return []

    async def no(*a, **k):
        raise AssertionError("a new identity is only ever taken at boot")

    monkeypatch.setattr(dn, "reidentify", no)
    monkeypatch.setattr(dn, "docker_stamped", still)
    await dn.check_home_copy(may_reidentify=False)
    assert dn.unresolved()
    monkeypatch.setattr(dn, "docker_stamped", gone)        # the admin removed it
    await dn.check_home_copy(may_reidentify=False)
    assert not dn.unresolved() and dn.create_refusal() is None


async def test_a_copy_question_that_opens_while_the_house_runs_is_noticed(monkeypatch) -> None:
    # Testing's go-dark run on c0b96847e: a doubt container made while the
    # house ran went unseen until a restart. The minute look runs in every
    # running core now, and tells Friend Houses when the question opens
    # (it goes dark) and when it settles (it starts again), once each.
    from domovoi.friend_houses import service

    dn.set_for_tests(HOUSE_A, required=True)
    dn._STATE.runs_rooms = True
    told: list[bool] = []
    monkeypatch.setattr(service, "schedule_reconcile", lambda: told.append(dn.unresolved()))
    monkeypatch.setattr(dn, "MOVE_RECHECK_SEC", 0)
    looks: list[int] = []

    async def look(**k):
        assert k == {"may_reidentify": False}
        looks.append(1)
        if len(looks) == 2:
            dn._STATE.home_problem = "another copy made a container"
        elif len(looks) >= 4:
            dn._STATE.home_problem = None
            dn._STATE.runs_rooms = False          # ends the loop for the test
        return False

    monkeypatch.setattr(dn, "check_home_copy", look)
    await asyncio.wait_for(dn._home_watch_loop(), 5)
    assert len(looks) == 4 and told == [True, False]


async def test_the_minute_look_waits_for_the_boot_check(monkeypatch) -> None:
    dn.set_for_tests(HOUSE_A, required=True, verified=False)
    dn._STATE.runs_rooms = True
    monkeypatch.setattr(dn, "MOVE_RECHECK_SEC", 0)
    turns: list[int] = []

    async def look(**k):
        raise AssertionError("looked before the boot's own check")

    real_ready = dn.ready

    def ready():
        turns.append(1)
        if len(turns) >= 3:
            dn._STATE.runs_rooms = False
        return real_ready()

    monkeypatch.setattr(dn, "check_home_copy", look)
    monkeypatch.setattr(dn, "ready", ready)
    await asyncio.wait_for(dn._home_watch_loop(), 5)
    assert len(turns) == 3


async def test_a_running_core_starts_the_minute_look_at_boot(monkeypatch) -> None:
    dn.set_for_tests(HOUSE_A)

    async def settled(**k):
        return True

    monkeypatch.setattr(dn, "settle", settled)
    monkeypatch.setattr(dn, "_docker_present", lambda: True)
    monkeypatch.setattr(dn, "MOVE_RECHECK_SEC", 3600)
    await dn.boot(use_docker=True)
    assert dn._STATE.home_watch is not None and not dn._STATE.home_watch.done()


async def test_the_minute_look_never_takes_a_new_identity(monkeypatch, tmp_path) -> None:
    a, _ = _house_c(tmp_path)
    (a / dn.IDENTITY_FILE_NAME).write_text(f"instance_id {HOUSE_A}\n", encoding="utf-8")
    dn._STATE.home_since = time.time()
    dn._STATE.home_problem = "an open doubt"

    async def clear(sfx):
        return [(NAME, "a0" * 6, str(a), time.time() - 3600)]

    async def no(*a, **k):
        raise AssertionError("re-identified while running")

    monkeypatch.setattr(dn, "reidentify", no)
    assert await dn.check_home_copy(list_stamped=clear, may_reidentify=False) is False
    # Still said, naming what holds it now (never a new identity here).
    assert dn._STATE.home_problem == dn.doubt_line([(NAME, str(a))]) and dn.unresolved()


async def test_a_decoder_pool_makes_kills_and_removes_nothing_while_open(monkeypatch, tmp_path) -> None:
    """A friend's item arriving on a copy with the question open: no
    container is made, and the name (maybe the original's decoder, mid
    decode) is never removed, not even by the clean-up after a refused
    start."""
    from pathlib import Path

    from domovoi.plugins_runtime import isolated

    await _doubt(tmp_path)
    removed: list[str] = []
    spawned: list = []

    async def remove(name):
        removed.append(name)

    async def spawn(args):
        spawned.append(args)
        raise AssertionError("a decoder container was made")

    async def prepare():
        return "sha256:img"

    monkeypatch.setattr(isolated, "remove_container", remove)
    pool = isolated.DecoderPool("romm", install_dir=Path("."), manifest=None, spawn=spawn, prepare=prepare)
    pool.image_id, pool.image_state = "sha256:img", "ready"
    pool._prepared_at = pool._clock()
    got = await pool._instance_for("sam")
    assert isinstance(got, isolated.DecodeResult) and got.outcome == "unavailable"
    assert "settled" in got.reason
    assert removed == [] and spawned == [] and pool.instances == {}

    # And the start's own refusal, should the question open between the
    # pool's look and the start: no kill, so no removal.
    monkeypatch.setattr(dn, "unresolved", lambda: False)
    real_start = isolated._Instance.start

    async def start_after_question_opened(self, image_id):
        monkeypatch.setattr(dn, "unresolved", lambda: True)
        return await real_start(self, image_id)

    monkeypatch.setattr(isolated._Instance, "start", start_after_question_opened)
    got = await pool._instance_for("sam")
    assert isinstance(got, isolated.DecodeResult) and got.outcome == "unavailable"
    assert removed == [] and spawned == [] and pool.instances == {}


# ─── DKR-4b follow-ups: every doubtful container named; lines go once settled ──

async def test_the_doubt_line_names_every_container_that_holds_it(monkeypatch, tmp_path) -> None:
    a, _ = _house_c(tmp_path)
    kitchen, office = f"domovoi-mpd-kitchen-{SFX_A}", f"domovoi-mpd-office-{SFX_A}"

    def rows(*names):
        async def look(sfx):
            return [(n, "a0" * 6, str(a), time.time() - 3600) for n in names]
        return look

    await dn.check_home_copy(list_stamped=rows(kitchen, office))
    line = dn._STATE.home_problem or ""
    assert kitchen in line and office in line and f"docker rm -f {kitchen} {office}" in line
    await dn.check_home_copy(list_stamped=rows(kitchen), may_reidentify=False)   # office removed
    line = dn._STATE.home_problem or ""
    assert kitchen in line and office not in line and f"docker rm -f {kitchen})" in line
    await dn.check_home_copy(list_stamped=rows(), may_reidentify=False)          # kitchen too
    assert dn._STATE.home_problem is None and not dn.unresolved()


async def test_a_settled_doubt_starts_the_rooms_work_only_in_the_running_core(monkeypatch, tmp_path) -> None:
    a = await _ambiguous(tmp_path)
    ran: list[str] = []

    async def settled():
        ran.append("settled")
        return {}

    monkeypatch.setattr(mp, "doubt_settled", settled)

    async def gone(sfx):
        return []

    await dn.check_home_copy(list_stamped=gone, may_reidentify=False)       # tests, tools
    assert ran == [] and dn._STATE.settle_task is None
    dn._STATE.home_problem = "open"
    dn._STATE.runs_rooms = True                                             # the core booted with Docker
    await dn.check_home_copy(list_stamped=gone, may_reidentify=False)
    await dn._STATE.settle_task
    assert ran == ["settled"]
    del a


async def test_once_settled_the_lines_go_and_missing_players_are_made(monkeypatch, tmp_path) -> None:
    await _ambiguous(tmp_path)
    office, kitchen = f"domovoi-mpd-office-{SFX_A}", f"domovoi-mpd-kitchen-{SFX_A}"
    docker = _Docker(monkeypatch, **{kitchen: {"labels": {dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: dn._STATE.home,
                                                          dn.HOME_DIR_LABEL: dn._STATE.home_dir}}})
    with pytest.raises(RuntimeError):
        await _create(office)                                      # not made: the doubt
    await mp._ensure_container(name=kitchen, image="i", control_port=6650, http_port=8050,
                               music_dir="/srv/elsewhere", volume_name="v", room_id="kitchen",
                               check_music_mount=True)            # not made again: the doubt
    assert len(mp.ownership_problems()) == 2
    dn._STATE.home_problem = None                                  # settled on the minute look
    _db(monkeypatch, ("office", 6651, 8051, office))
    got = await mp.doubt_settled()
    assert got == {"made": ["office"], "later": [kitchen], "failed": []}
    assert mp.ownership_problems() == [] and office in docker.containers
    assert docker.containers[kitchen].get("music") != "/srv/elsewhere"    # remade at the next start


# ─── the short-lived unnamed container: what makes one, and its gate ─────

async def test_the_volume_hand_over_runs_only_after_the_gate(monkeypatch, tmp_path) -> None:
    """The unnamed ``--rm`` container with the house's labels that lives a
    few seconds is _own_data_volume (chown of the room's data volume before
    its player is made): only ever inside _create_container, after
    create_refusal()."""
    await _ambiguous(tmp_path)
    docker = _Docker(monkeypatch)
    with pytest.raises(RuntimeError, match="not made"):
        await _create()
    assert not [c for c in docker.calls if c[:2] == ("run", "--rm")]
    dn._STATE.home_problem = None
    await _create()
    (hand,) = [c for c in docker.calls if c[:2] == ("run", "--rm")]
    assert "--name" not in hand and "org.domovoi.role=room-player-volume" in hand


async def test_the_wake_trainer_makes_and_removes_nothing_while_open(monkeypatch, tmp_path) -> None:
    from domovoi import wake_trainer_setup as wt

    await _ambiguous(tmp_path)
    ran: list = []
    failed: list = []
    monkeypatch.setattr(wt, "_run", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(wt, "_stream", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(wt, "_progress", lambda *a, **k: None)
    monkeypatch.setattr(wt, "_fail", lambda stage, error, tail, **k: failed.append(error))
    with pytest.raises(wt.Refused, match="can't tell yet"):
        wt._probe_gpu()
    assert wt._warm() is False and "can't tell yet" in failed[0]
    assert ran == []


# ─── DKR-4c follow-ups ───────────────────────────────────────────────────

class _Rooms:
    """mpd_rooms as a stand-in database: retire() drops a room's row."""

    def __init__(self, monkeypatch, *rows: tuple) -> None:
        from contextlib import asynccontextmanager

        from domovoi.db import session as db_session
        from domovoi.tests.test_docker_names_ownership import _Result

        self.rows = {r[0]: r for r in rows}
        outer = self

        class _S:
            async def execute(self, stmt, params=None):
                sql = str(stmt)
                if sql.startswith("SELECT container_name"):
                    r = outer.rows.get((params or {}).get("r"))
                    return _Result([(r[3],)] if r else [])
                return _Result(list(outer.rows.values()))

        @asynccontextmanager
        async def scope():
            yield _S()

        monkeypatch.setattr(db_session, "session_scope", scope)

    def retire(self, room: str) -> None:
        self.rows.pop(room, None)


async def test_a_room_retired_before_its_turn_gets_no_player(monkeypatch, tmp_path) -> None:
    """doubt_settled read the rooms, then the room was retired: nothing is
    made for it (its ports may go to another room)."""
    _house_c(tmp_path)
    office = f"domovoi-mpd-office-{SFX_A}"
    rooms = _Rooms(monkeypatch, ("office", 6651, 8051, office))
    docker = _Docker(monkeypatch)
    real = mp._reconcile_room

    async def retired_first(*a, **k):
        rooms.retire("office")                      # retired while doubt_settled ran
        return await real(*a, **k)

    monkeypatch.setattr(mp, "_reconcile_room", retired_first)
    got = await mp.doubt_settled()
    assert got["made"] == [] and _made(docker) == []
    monkeypatch.setattr(mp, "_reconcile_room", real)


async def test_the_warm_retry_makes_no_player_for_a_retired_room(monkeypatch, tmp_path) -> None:
    _house_c(tmp_path)
    office = f"domovoi-mpd-office-{SFX_A}"
    rooms = _Rooms(monkeypatch, ("office", 6651, 8051, office))
    rooms.retire("office")
    docker = _Docker(monkeypatch)
    still = await mp.retry_warm([("office", 6651, 8051, office)], delays=(0.0,))
    assert still == [] and _made(docker) == []
    # Recorded (or recorded again): made as before.
    rooms.rows["office"] = ("office", 6651, 8051, office)
    assert await mp.retry_warm([("office", 6651, 8051, office)], delays=(0.0,)) == []
    assert [c for c in docker.calls if c[:2] == ("run", "-d")]


async def test_a_remake_held_by_the_doubt_is_a_soft_line_until_it_is_made(monkeypatch, tmp_path) -> None:
    await _ambiguous(tmp_path)
    kitchen = f"domovoi-mpd-kitchen-{SFX_A}"
    docker = _Docker(monkeypatch, **{kitchen: {"labels": {dn.HOUSE_LABEL: SFX_A, dn.HOME_LABEL: dn._STATE.home,
                                                          dn.HOME_DIR_LABEL: dn._STATE.home_dir}}})
    await mp._ensure_container(name=kitchen, image="i", control_port=6650, http_port=8050,
                               music_dir="/srv/elsewhere", volume_name="v", room_id="kitchen",
                               check_music_mount=True)
    dn._STATE.home_problem = None
    _Rooms(monkeypatch, ("kitchen", 6650, 8050, kitchen))
    await mp.doubt_settled()
    line = mp.later_line("kitchen", kitchen, "making it again for the new music folder")
    assert line == (f"kitchen's music player ({kitchen}) is made again at the next restart, for "
                    "the new music folder; until then it plays as before.")
    assert ("warn", line) in dn.problems() and mp.ownership_problems() == []
    # The next start's warm remakes it: the line goes.
    await mp._ensure_container(name=kitchen, image="i", control_port=6650, http_port=8050,
                               music_dir="/srv/elsewhere", volume_name="v", room_id="kitchen",
                               check_music_mount=True)
    assert mp.later_notes() == [] and dn.problems() == []
    del docker


async def test_the_trainer_refuses_with_the_doubt_never_the_cpu_offer(monkeypatch, tmp_path) -> None:
    from domovoi import wake_trainer_setup as wt

    await _ambiguous(tmp_path)
    with pytest.raises(wt.Refused) as got:
        await wt.start(cpu_ok=False)
    msg = str(got.value)
    assert msg == wt.doubt_refusal(dn.create_refusal() or "")
    assert "CPU" not in msg and "GPU" not in msg and "Health" in msg
    # A job already past the start when the question opened: its words,
    # no "use the CPU" offer.
    failed: list = []
    monkeypatch.setattr(wt, "source_tree_id", lambda: "src")
    monkeypatch.setattr(wt, "_build", lambda src: True)
    monkeypatch.setattr(wt, "_progress", lambda *a, **k: None)
    monkeypatch.setattr(wt, "_fail", lambda stage, error, tail, **k: failed.append((error, k)))
    await wt._job(False, [{"name": "a GPU"}], 8, 4)
    (error, extra), = failed
    assert error == msg and "needs_cpu_confirm" not in extra


# ─── DKR-4c re-run: the minute look shrinks the line (through the watch loop) ─

@pytest.mark.parametrize("original_file", ["unreadable", "readable-again"])
async def test_the_watch_loop_rewrites_the_line_after_one_of_two_is_removed(
        monkeypatch, tmp_path, original_file) -> None:
    """Testing's re-run: office removed, the line still named both 73 s
    later. The original's docker-names.txt was readable again by then, so
    the minute look took the "clear" branch, which returned before it
    rewrote the line. Driven here through _home_watch_loop itself."""
    import asyncio

    a, _ = _house_c(tmp_path)
    kitchen, office = f"domovoi-mpd-kitchen-{SFX_A}", f"domovoi-mpd-office-{SFX_A}"
    present = [kitchen, office]
    looks: list[int] = []

    async def stamped(sfx):
        looks.append(len(present))
        return [(n, "a0" * 6, str(a), time.time() - 3600) for n in present]

    async def no(*args, **kw):
        raise AssertionError("a running core never takes a new identity")

    monkeypatch.setattr(dn, "docker_stamped", stamped)
    monkeypatch.setattr(dn, "reidentify", no)
    monkeypatch.setattr(dn, "MOVE_RECHECK_SEC", 0.01)
    await dn.check_home_copy(may_reidentify=False)              # the boot's doubt, as stored
    before = dn._STATE.home_problem or ""
    assert kitchen in before and office in before
    if original_file == "readable-again":
        (a / dn.IDENTITY_FILE_NAME).write_text(f"instance_id {HOUSE_A}\n", encoding="utf-8")
    present.remove(office)                                      # docker rm -f office
    n = len(looks)
    task = asyncio.get_running_loop().create_task(dn._home_watch_loop())
    try:
        for _ in range(200):
            if len(looks) > n:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)
    finally:
        task.cancel()
    line = dn._STATE.home_problem or ""
    assert line == dn.doubt_line([(kitchen, str(a))])
    assert office not in line and f"docker rm -f {kitchen})" in line
    assert dn.unresolved()


# ─── DKR-4d re-run: a retire between the re-check and the docker run ─────

async def test_a_retire_after_the_re_check_waits_for_the_make_and_leaves_no_orphan(
        monkeypatch, tmp_path) -> None:
    """Testing's timeline: the settle's re-check saw the den row, the purge
    deleted it, then the docker run made den's player: an orphan holding
    den's ports. Interleaved here exactly so: the retire starts right after
    the re-check and before the run."""
    import asyncio

    from domovoi.tests.test_docker_names_ownership import _Result

    _house_c(tmp_path)
    den = f"domovoi-mpd-den-{SFX_A}"
    rooms = _Rooms(monkeypatch, ("den", 6652, 8052, den))
    # The stand-in database also deletes (the retire's row).
    from contextlib import asynccontextmanager

    from domovoi.db import session as db_session

    outer_scope = db_session.session_scope

    class _Del:
        def __init__(self, inner):
            self.inner = inner

        async def execute(self, stmt, params=None):
            if str(stmt).startswith("DELETE"):
                gone = rooms.rows.pop((params or {}).get("r"), None)
                return _Result([(1,)] if gone else [])
            return await self.inner.execute(stmt, params)

    @asynccontextmanager
    async def scope():
        async with outer_scope() as s:
            yield _Del(s)

    monkeypatch.setattr(db_session, "session_scope", scope)
    docker = _Docker(monkeypatch)
    real_check = mp._room_recorded
    retire: dict = {}

    async def check_then_retire(room_id, container):
        ok = await real_check(room_id, container)
        # The admin's purge arrives now, after the re-check, before the run.
        retire["task"] = asyncio.get_running_loop().create_task(mp.remove_room("den"))
        for _ in range(20):
            await asyncio.sleep(0)            # let it run as far as it can
        return ok

    monkeypatch.setattr(mp, "_room_recorded", check_then_retire)
    outcome = await mp._reconcile_room("den", 6652, 8052, den)
    got = await asyncio.wait_for(retire["task"], 5)
    assert outcome == "created"
    assert got == {"container": True, "row": True}, "the retire waited, then removed the new player"
    assert den not in docker.containers and "den" not in rooms.rows      # no orphan, no row
    run_at = next(i for i, c in enumerate(docker.calls) if c[:2] == ("run", "-d"))
    rm_at = next(i for i, c in enumerate(docker.calls) if c[:2] == ("rm", "-f"))
    assert run_at < rm_at


async def test_a_retire_that_runs_first_leaves_nothing_to_make(monkeypatch, tmp_path) -> None:
    import asyncio

    _house_c(tmp_path)
    den = f"domovoi-mpd-den-{SFX_A}"
    rooms = _Rooms(monkeypatch, ("den", 6652, 8052, den))
    docker = _Docker(monkeypatch)
    lock = mp._room_lock("den")
    await lock.acquire()                       # the retire holds the room
    make = asyncio.get_running_loop().create_task(mp._reconcile_room("den", 6652, 8052, den))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not make.done() and _made(docker) == []    # the make waits for the retire
    rooms.retire("den")
    lock.release()
    assert await make == "retired" and _made(docker) == []


# ─── the warm takes the room lock too ────────────────────────────────────

def _deleting_rooms(monkeypatch, rooms) -> None:
    """The stand-in database also deletes a room's row (the retire)."""
    from contextlib import asynccontextmanager

    from domovoi.db import session as db_session
    from domovoi.tests.test_docker_names_ownership import _Result

    outer_scope = db_session.session_scope

    class _Del:
        def __init__(self, inner):
            self.inner = inner

        async def execute(self, stmt, params=None):
            if str(stmt).startswith("DELETE"):
                gone = rooms.rows.pop((params or {}).get("r"), None)
                return _Result([(1,)] if gone else [])
            return await self.inner.execute(stmt, params)

    @asynccontextmanager
    async def scope():
        async with outer_scope() as s:
            yield _Del(s)

    monkeypatch.setattr(db_session, "session_scope", scope)


async def test_a_purge_right_after_boot_waits_for_the_warm_and_leaves_no_orphan(monkeypatch, tmp_path) -> None:
    """The warm read the rooms, re-checked den's row, and the admin's purge
    arrives before its docker run: the purge waits, then removes the new
    player and the row."""
    import asyncio

    _house_c(tmp_path)
    den = f"domovoi-mpd-den-{SFX_A}"
    rooms = _Rooms(monkeypatch, ("den", 6652, 8052, den))
    _deleting_rooms(monkeypatch, rooms)
    docker = _Docker(monkeypatch)
    monkeypatch.setattr(mp, "schedule_warm_retry", lambda rooms: None)
    real_check = mp._room_recorded
    retire: dict = {}

    async def check_then_retire(room_id, container):
        ok = await real_check(room_id, container)
        retire["task"] = asyncio.get_running_loop().create_task(mp.remove_room("den"))
        for _ in range(20):
            await asyncio.sleep(0)
        return ok

    monkeypatch.setattr(mp, "_room_recorded", check_then_retire)
    assert await mp.warm_known_rooms() == 1
    assert await asyncio.wait_for(retire["task"], 5) == {"container": True, "row": True}
    assert den not in docker.containers and "den" not in rooms.rows
    assert "den" not in mpd_module._room_ports


async def test_a_purge_before_the_warm_s_turn_leaves_nothing_to_warm(monkeypatch, tmp_path) -> None:
    import asyncio

    _house_c(tmp_path)
    den = f"domovoi-mpd-den-{SFX_A}"
    rooms = _Rooms(monkeypatch, ("den", 6652, 8052, den))
    docker = _Docker(monkeypatch)
    monkeypatch.setattr(mp, "schedule_warm_retry", lambda rooms: None)
    lock = mp._room_lock("den")
    await lock.acquire()                      # the purge holds den
    warm = asyncio.get_running_loop().create_task(mp.warm_known_rooms())
    for _ in range(20):
        await asyncio.sleep(0)
    assert not warm.done() and _made(docker) == []
    rooms.retire("den")
    lock.release()
    assert await warm == 0 and _made(docker) == []
    assert "den" not in mpd_module._room_ports


async def test_the_moved_media_folders_and_the_rebuild_skip_a_retired_room(monkeypatch, tmp_path) -> None:
    from domovoi import self_restart
    from domovoi.container_guard import engine

    _house_c(tmp_path)
    den = f"domovoi-mpd-den-{SFX_A}"
    rooms = _Rooms(monkeypatch, ("den", 6652, 8052, den))
    docker = _Docker(monkeypatch)
    real_check = mp._room_recorded

    async def retired_meanwhile(room_id, container):
        rooms.retire("den")                   # retired after the rooms were read
        return await real_check(room_id, container)

    monkeypatch.setattr(mp, "_room_recorded", retired_meanwhile)
    (entry,) = await mp.recreate_rooms("the media folders moved")
    assert entry["error"] == "the room was retired meanwhile" and _made(docker) == []

    async def none(*a, **k):
        return None

    async def image_id(tag):
        return "sha256:new"

    async def baseline(*a, **k):
        return "recorded"

    rooms.rows["den"] = ("den", 6652, 8052, den)
    monkeypatch.setattr(mp, "rebuild_unavailable", lambda: None)
    monkeypatch.setattr(self_restart, "underway", lambda: False)
    monkeypatch.setattr(mp, "_build_image", none)
    monkeypatch.setattr(mp, "_image_id", image_id)
    monkeypatch.setattr(engine, "note_mpd_image", baseline)
    (entry,) = (await mp.rebuild_image())["rooms"]
    assert entry["error"] == "the room was retired meanwhile" and _made(docker) == []
