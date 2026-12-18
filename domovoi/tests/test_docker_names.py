"""One house's Docker names (domovoi/docker_names.py, SDK 1.27): two
houses on one machine never share a container, volume, compose project or
network name, never judge or remove each other's objects, and an upgraded
house keeps every object it has, as it is.

Docker is always faked; the database tests use the lane's test database."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from domovoi import docker_names as dn
from domovoi.container_guard.detect import detect
from domovoi.container_guard.docker_cli import Claimer, parse_ps
from domovoi.container_guard.expected import (
    ExpectedSet,
    declared_containers,
    decoder_expectations,
    direct_expectation,
    listener_expectation,
    plugin_expectations,
    tor_expectation,
)
from domovoi.container_guard.model import (
    RUNNING,
    TAMPER,
    DockerView,
    Expected,
    Listed,
    Observed,
)
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_plugin_uninstall_ownership import runtime  # noqa: F401 (fixture)

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"
HOUSE_B = "9f8e7d6c-0000-4000-8000-000000000002"
SFX_A, SFX_B = "1a2b3c4d", "9f8e7d6c"
FH_ADOPTED = {(dn.CORE, dn.FH_GROUP): (True, dn.FH_BASES)}
FH_DECLINED = {(dn.CORE, dn.FH_GROUP): (False, dn.FH_BASES)}
NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _clean_identity():
    dn.reset_for_tests()
    yield
    dn.reset_for_tests()


# ─── names ────────────────────────────────────────────────────────────────

def test_before_the_identity_is_read_every_name_is_the_bare_base() -> None:
    assert dn.docker_name("domovoi-tor") == "domovoi-tor"
    assert dn.labels() == {} and dn.label_args() == []


@pytest.mark.parametrize("base", [
    "domovoi-tor",                 # a container
    "domovoi-mpd-kitchen-data",    # a volume
    "domovoi-romm",                # a compose project
    "jellyfin-net",                # a network
])
def test_every_kind_of_object_gets_the_house_suffix(base) -> None:
    dn.set_for_tests(HOUSE_A)
    assert dn.docker_name(base) == f"{base}-{SFX_A}"
    # Already suffixed: not twice.
    assert dn.docker_name(f"{base}-{SFX_A}") == f"{base}-{SFX_A}"
    # A compose project name stays valid (lower case, digits, dashes).
    assert re.fullmatch(r"[a-z0-9][a-z0-9_-]*", dn.docker_name("domovoi-romm"))
    assert dn.label_args() == ["--label", f"org.domovoi.house={SFX_A}"]


def test_two_houses_name_the_same_base_differently() -> None:
    dn.set_for_tests(HOUSE_A)
    a = dn.docker_name("domovoi-romm")
    dn.set_for_tests(HOUSE_B)
    b = dn.docker_name("domovoi-romm")
    assert a != b and a.startswith("domovoi-romm-") and b.startswith("domovoi-romm-")


def test_an_adopted_base_keeps_its_bare_name_for_its_owner_only() -> None:
    dn.set_for_tests(HOUSE_A, {("plugin:romm", "romm"): (True, ("domovoi-romm",))})
    assert dn.docker_name("domovoi-romm", "plugin:romm") == "domovoi-romm"
    assert dn.docker_name("domovoi-romm", "plugin:other") == f"domovoi-romm-{SFX_A}"


def test_ownership_is_the_label_or_an_adopted_name() -> None:
    dn.set_for_tests(HOUSE_A, {("plugin:romm", "romm"): (True, ("domovoi-romm",))})
    mine = {dn.HOUSE_LABEL: SFX_A}
    theirs = {dn.HOUSE_LABEL: SFX_B}
    assert dn.owns(f"domovoi-romm-{SFX_A}", mine)
    assert dn.owns("domovoi-romm", None, owner="plugin:romm")           # adopted, unlabelled
    assert not dn.owns("domovoi-romm", theirs, owner="plugin:romm")     # another house's, same name
    assert not dn.owns(f"domovoi-romm-{SFX_B}", theirs)
    assert not dn.owns("domovoi-jellyfin", None)                        # bare, never adopted
    assert not dn.owns("domovoi-romm", None, owner="plugin:other")


# ─── the identity in the database ─────────────────────────────────────────

@requires_db
async def test_the_suffix_is_made_once_and_stays_across_boots(db_session) -> None:
    first = await dn.load()
    dn.reset_for_tests()
    second = await dn.load()                      # the next boot
    assert first == second and re.fullmatch(r"[0-9a-f]{8}", first)
    async with dn._session() as s:
        n = (await s.execute(text("SELECT count(*) FROM house_identity"))).scalar()
    assert n == 1


@requires_db
async def test_another_house_gets_another_suffix(db_session) -> None:
    mine = await dn.load()
    async with dn._session() as s:                # a second house: its own database
        await s.execute(text("DELETE FROM house_identity"))
    dn.reset_for_tests()
    other = await dn.load()
    assert mine != other


# ─── the core's Friend Houses containers ──────────────────────────────────

def _inspect(table: dict[str, Any]):
    async def look(name: str):
        value = table.get(name)
        if isinstance(value, Exception):
            raise value
        return value
    return look


@requires_db
async def test_a_legacy_tor_mounting_this_houses_folder_is_adopted(db_session, tmp_path) -> None:
    await dn.load()
    root = tmp_path / "friend-houses"
    out = await dn.adopt_core_legacy(
        inspect=_inspect({"domovoi-tor": [(str(root / "tor" / "data"), "/var/lib/fh"),
                                          (str(root / "tor" / "run"), "/run/fh")]}),
        root=root,
    )
    assert out == "adopted"
    for base in dn.FH_BASES:
        assert dn.docker_name(base) == base           # all three keep their names
    # Recorded once: a later look changes nothing.
    again = await dn.adopt_core_legacy(inspect=_inspect({}), root=root)
    assert again == "decided" and dn.decision(dn.CORE, dn.FH_GROUP) is True


@requires_db
async def test_a_legacy_tor_of_another_house_is_not_adopted(db_session, tmp_path) -> None:
    await dn.load()
    out = await dn.adopt_core_legacy(
        inspect=_inspect({"domovoi-tor": [("/home/sam/.domovoi/friend-houses/tor/data", "/var/lib/fh")]}),
        root=tmp_path / "friend-houses",
    )
    assert out == "declined"
    assert dn.docker_name("domovoi-tor") == f"domovoi-tor-{dn.suffix()}"


@requires_db
async def test_docker_not_answering_decides_nothing(db_session, tmp_path) -> None:
    await dn.load()
    out = await dn.adopt_core_legacy(
        inspect=_inspect({"domovoi-tor": dn.DockerUnavailable("daemon down")}), root=tmp_path)
    assert out == "unknown" and dn.decision(dn.CORE, dn.FH_GROUP) is None
    async with dn._session() as s:
        assert (await s.execute(text("SELECT count(*) FROM docker_adoptions"))).scalar() == 0


def test_mount_sources_compare_across_docker_desktop_forms() -> None:
    assert dn.under("/run/desktop/mnt/host/c/Users/alex/.domovoi/friend-houses/tor",
                    r"C:\Users\alex\.domovoi\friend-houses")
    assert dn.under("/home/alex/.domovoi/friend-houses/tor/data", "/home/alex/.domovoi/friend-houses")
    assert not dn.under("/home/alex/.domovoi/friend-houses-old/tor", "/home/alex/.domovoi/friend-houses")


class _FakeTorDocker:
    """tor_runtime._docker: an existing container on the current image."""

    def __init__(self, exists: bool = True, policy: str = "no", layout: str = "2") -> None:
        self.calls: list[tuple[str, ...]] = []
        self.exists = exists
        self.policy = policy
        self.layout = layout   # tor_runtime.LAYOUT_LABEL's value ("<no value>": before the split)

    async def __call__(self, *args: str, timeout: float = 60.0, stdin: bytes | None = None):
        self.calls.append(args)
        if args[0] == "inspect":
            if not self.exists:
                return 1, "", "No such object"
            if "RestartPolicy" in args[2]:
                return 0, self.policy + "\n", ""
            if "fh-tor-layout" in args[2]:
                return 0, self.layout + "\n", ""
            if "json .Config.Labels" in args[2]:
                return 0, "{}\n", ""
            return 0, "sha256:img\n", ""
        return 0, "", ""


async def _no_image() -> str:
    return "sha256:img"


async def _no_network() -> None:
    return None


async def test_an_upgraded_house_starts_its_adopted_tor_without_renaming_or_recreating(
        monkeypatch, tmp_path) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, FH_ADOPTED)
    docker = _FakeTorDocker(exists=True)
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(rt, "ensure_image", _no_image)
    monkeypatch.setattr(rt, "ensure_network", _no_network)
    await rt.start(data=tmp_path / "d", run=tmp_path / "r")
    # Both Tors (R8M-STRANGER-2) under their adopted names, neither made again.
    assert [c for c in docker.calls if c[0] == "start"] == [("start", "domovoi-tor"),
                                                             ("start", "domovoi-fh-torclient")]
    assert not any(c[0] in ("rm", "run", "rename", "create") for c in docker.calls)


async def test_a_tor_from_before_the_split_is_made_again_with_the_new_mounts(monkeypatch, tmp_path) -> None:
    """A 1.5.1 (or earlier 1.6.0) house's one Tor mounted the whole run
    folder, SOCKS included: on upgrade it is made again under the same name,
    serving only, with the listener's folder alone (R8M-STRANGER-2)."""
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, FH_ADOPTED)
    docker = _FakeTorDocker(exists=True, layout="<no value>")
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(rt, "ensure_image", _no_image)
    monkeypatch.setattr(rt, "ensure_network", _no_network)
    assert await rt.image_current() is False
    docker.calls.clear()
    await rt.start(data=tmp_path / "d", run=tmp_path / "r")
    assert ("rm", "-f", "domovoi-tor") in docker.calls
    serve = [c for c in docker.calls if c[0] == "run" and "domovoi-tor" in c][0]
    assert f"{tmp_path / 'r' / 'listen'}:/run/fh/listen" in serve
    assert f"{tmp_path / 'r'}:/run/fh" not in serve
    assert "org.domovoi.fh-tor-layout=2" in serve


async def test_a_fresh_house_makes_a_suffixed_labelled_tor(monkeypatch, tmp_path) -> None:
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, FH_DECLINED)
    docker = _FakeTorDocker(exists=False)
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(rt, "ensure_image", _no_image)
    monkeypatch.setattr(rt, "ensure_network", _no_network)
    await rt.start(data=tmp_path / "d", run=tmp_path / "r")
    run = [c for c in docker.calls if c[0] == "run"][0]
    assert run[run.index("--name") + 1] == f"domovoi-tor-{SFX_A}"
    assert f"org.domovoi.house={SFX_A}" in run
    assert f"{tmp_path / 'd'}:/var/lib/fh" in run      # the same keys folder


async def test_friend_houses_waits_while_its_names_are_unknown(monkeypatch, tmp_path) -> None:
    """Docker didn't answer at boot: the start decides first, and while it
    still can't, nothing is created (never a second Tor on the same keys)."""
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A)
    docker = _FakeTorDocker(exists=False)
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(rt, "ensure_image", _no_image)
    monkeypatch.setattr(rt, "ensure_network", _no_network)

    async def unknown(**kw):
        return "unknown"

    monkeypatch.setattr(dn, "adopt_core_legacy", unknown)
    with pytest.raises(rt.DockerFailed):
        await rt.start(data=tmp_path / "d", run=tmp_path / "r")
    assert docker.calls == []


def test_the_listener_and_fast_transfer_containers_follow_the_group(tmp_path) -> None:
    from domovoi.friend_houses import direct_runtime as drt
    from domovoi.friend_houses import listener_runtime as lrt

    dn.set_for_tests(HOUSE_A, FH_DECLINED)
    args = lrt.run_args(image_id="sha256:x", keys=tmp_path / "k", files=tmp_path / "f",
                        sockets=tmp_path / "s", uid=1, gid=1)
    assert args[args.index("--name") + 1] == f"domovoi-fh-listener-{SFX_A}"
    assert f"org.domovoi.house={SFX_A}" in args
    args = drt.run_args(image_id="sha256:x", outbox=tmp_path / "o", inbox=tmp_path / "i", port=6372)
    assert args[args.index("--name") + 1] == f"domovoi-fh-direct-{SFX_A}"
    dn.set_for_tests(HOUSE_A, FH_ADOPTED)
    args = lrt.run_args(image_id="sha256:x", keys=tmp_path / "k", files=tmp_path / "f",
                        sockets=tmp_path / "s", uid=1, gid=1)
    assert args[args.index("--name") + 1] == "domovoi-fh-listener"


def test_the_guard_expects_the_friend_houses_names_the_house_uses() -> None:
    dn.set_for_tests(HOUSE_A, FH_ADOPTED)
    assert tor_expectation(running=True, image_id=None).name == "domovoi-tor"
    dn.set_for_tests(HOUSE_A, FH_DECLINED)
    assert tor_expectation(running=True, image_id=None).name == f"domovoi-tor-{SFX_A}"
    assert listener_expectation(image_id=None).name == f"domovoi-fh-listener-{SFX_A}"
    assert direct_expectation(image_id=None).name == f"domovoi-fh-direct-{SFX_A}"


# ─── the music players ────────────────────────────────────────────────────

class _FakeMpdDocker:
    def __init__(self, monkeypatch) -> None:
        from domovoi import mpd_provisioner

        self.calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(mpd_provisioner, "_run_docker", self.run)
        monkeypatch.setattr(mpd_provisioner, "run_user", lambda: "1000:1000")
        monkeypatch.setattr(mpd_provisioner, "run_groups", lambda: [])
        monkeypatch.setattr(mpd_provisioner, "_nested_mountpoints", lambda music_dir: [])

    async def run(self, *args: str, timeout: float = 60.0):
        self.calls.append(args)
        return 0, "id\n", ""


async def test_a_new_room_gets_a_suffixed_labelled_player_and_volume(monkeypatch, tmp_path) -> None:
    from domovoi import mpd_provisioner as mp

    dn.set_for_tests(HOUSE_A)
    monkeypatch.setattr(mp, "_room_containers", {})
    name = mp._container_name("office")
    volume = mp._volume_name("office", name)
    assert name == f"domovoi-mpd-office-{SFX_A}"
    assert volume == f"domovoi-mpd-office-data-{SFX_A}"
    docker = _FakeMpdDocker(monkeypatch)
    await mp._create_container(name=name, image="domovoi-mpd:latest", control_port=6650,
                               http_port=8050, music_dir=str(tmp_path), volume_name=volume)
    create, chown, make = [c for c in docker.calls if c[0] != "inspect"]
    assert create == ("volume", "create", "--label", f"org.domovoi.house={SFX_A}", volume)
    assert f"org.domovoi.house={SFX_A}" in chown and f"org.domovoi.house={SFX_A}" in make
    assert make[make.index("--name") + 1] == name


async def test_an_existing_room_keeps_its_bare_player_and_volume(monkeypatch, tmp_path) -> None:
    from domovoi import mpd_provisioner as mp

    dn.set_for_tests(HOUSE_A)
    monkeypatch.setattr(mp, "_room_containers", {})
    mp._note_container("kitchen", "domovoi-mpd-kitchen")   # its mpd_rooms row
    assert mp._container_name("kitchen") == "domovoi-mpd-kitchen"
    assert mp._volume_name("kitchen", "domovoi-mpd-kitchen") == "domovoi-mpd-kitchen-data"
    docker = _FakeMpdDocker(monkeypatch)
    await mp._create_container(name="domovoi-mpd-kitchen", image="domovoi-mpd:latest",
                               control_port=6650, http_port=8050, music_dir=str(tmp_path),
                               volume_name="domovoi-mpd-kitchen-data")
    # No volume of its own is made: the old one, with its playlists, is used.
    assert [c[0] for c in docker.calls if c[0] != "inspect"] == ["run", "run"]
    assert "domovoi-mpd-kitchen-data:/var/lib/mpd" in docker.calls[1]


# ─── the wake-word trainer ────────────────────────────────────────────────

def _wrapper(monkeypatch, house: str):
    import importlib.util

    monkeypatch.setenv("WAKE_TRAINER_HOUSE", house)
    path = Path(__file__).resolve().parents[2] / "scripts" / "wake_word" / "train_wake_word.py"
    spec = importlib.util.spec_from_file_location("_wake_wrapper_names", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_trainer_stops_only_this_houses_training(monkeypatch) -> None:
    mod = _wrapper(monkeypatch, SFX_A)
    seen: list[list[str]] = []

    def fake(argv, timeout):
        seen.append(argv)
        return None

    monkeypatch.setattr(mod, "_docker", fake)
    monkeypatch.setattr(mod, "scrub_cache", lambda *a, **k: False)
    mod.remove_training_containers("test")
    assert seen[0][:2] == ["ps", "-a"] and "label=org.domovoi.wake-train" in seen[0]
    assert mod.house_labels() == ["--label", f"org.domovoi.house={SFX_A}"]


def test_the_trainer_by_hand_keeps_its_old_clean_up(monkeypatch) -> None:
    mod = _wrapper(monkeypatch, "")
    assert mod.house_filter() == [] and mod.house_labels() == []


def test_the_worker_hands_the_trainer_this_houses_names(monkeypatch) -> None:
    from domovoi.workers import wake_word_trainer as wwt

    for key in ("WAKE_TRAINER_CONTAINER", "WAKE_TRAINER_PREVIEW_CONTAINER", "WAKE_TRAINER_HOUSE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(wwt, "_env_file_trainer_keys", lambda: {})
    dn.set_for_tests(HOUSE_A)
    env = wwt.trainer_env(600)
    assert env["WAKE_TRAINER_CONTAINER"] == f"domovoi-wake-train-{SFX_A}"
    assert env["WAKE_TRAINER_PREVIEW_CONTAINER"] == f"domovoi-wake-preview-{SFX_A}"
    assert env["WAKE_TRAINER_HOUSE"] == SFX_A


# ─── plugins' decoders ────────────────────────────────────────────────────

def test_decoder_containers_are_suffixed_and_labelled() -> None:
    from domovoi.plugins_runtime import isolated

    dn.set_for_tests(HOUSE_A)
    args = isolated.run_args("cards", 0, "sha256:x")
    assert args[args.index("--name") + 1] == f"domovoi-plugin-dec-cards-0-{SFX_A}"
    assert f"org.domovoi.house={SFX_A}" in args

    class Row:
        slug, name, status = "cards", "Cards", "ok"
        manifest = {"isolated": {}}

    names = {e.name for e in decoder_expectations([Row()], {})}
    assert f"domovoi-plugin-dec-cards-0-{SFX_A}" in names


# ─── the guard: two houses side by side ───────────────────────────────────

def _listed_ps(rows: list[dict[str, str]]) -> dict[str, Listed]:
    import json

    return parse_ps("\n".join(json.dumps({"id": r["id"], "names": r["name"], "project": "",
                                          "service": "", "house": r.get("house", ""),
                                          "state": "running"}) for r in rows))


def _obs(name: str, cid: str, house: str = "", image_id: str = "sha256:" + "4" * 64) -> Observed:
    labels = {dn.HOUSE_LABEL: house} if house else {}
    return Observed(id=cid, name=name, status="running", running=True,
                    config_image="domovoi-mpd:latest", image_id=image_id, labels=labels)


def _house_view(house_of: dict[str, str]) -> DockerView:
    """Both houses' containers on one Docker: tor, a room player and a
    decoder each, under the same bases."""
    v = DockerView(ok=True)
    for i, (name, house) in enumerate(sorted(house_of.items())):
        cid = f"{i:x}" * 64
        cid = cid[:64]
        v.listed[name] = Listed(id=cid, name=name, house=house)
        v.containers[name] = _obs(name, cid, house)
    return v


def _expected_for(instance: str) -> ExpectedSet:
    dn.set_for_tests(instance, FH_DECLINED)
    exp = ExpectedSet(house=dn.suffix(), mpd_prefix="domovoi-mpd-",
                      mpd_tag_ref="domovoi-mpd:latest", mpd_image_id="sha256:" + "4" * 64)
    exp.add([tor_expectation(running=True, image_id="sha256:" + "4" * 64)])
    exp.add([Expected(name=dn.docker_name("domovoi-mpd-kitchen"), owner="core", role="mpd",
                      label="the music player for kitchen", state=RUNNING, required=True,
                      image_ref="domovoi-mpd:latest", image_id="sha256:" + "4" * 64,
                      room_id="kitchen")])

    class Row:
        slug, name, status = "cards", "Cards", "ok"
        manifest = {"isolated": {}}

    exp.add(decoder_expectations([Row()], {"cards": "sha256:" + "4" * 64}))
    return exp


@pytest.mark.parametrize("me,other", [(HOUSE_A, SFX_B), (HOUSE_B, SFX_A)])
def test_two_houses_guards_never_touch_each_others_containers(me, other) -> None:
    mine = me.replace("-", "")[:8]
    v = _house_view({
        f"domovoi-tor-{SFX_A}": SFX_A, f"domovoi-tor-{SFX_B}": SFX_B,
        f"domovoi-mpd-kitchen-{SFX_A}": SFX_A, f"domovoi-mpd-kitchen-{SFX_B}": SFX_B,
        f"domovoi-plugin-dec-cards-0-{SFX_A}": SFX_A, f"domovoi-plugin-dec-cards-0-{SFX_B}": SFX_B,
    })
    exp = _expected_for(me)
    claim = Claimer(exp.claimed_names(), compose_project=None, prefixes=exp.prefixes(), house=mine)
    assert not any(claim(c) for c in v.listed.values() if c.house == other)   # never inspected
    det = detect(exp, v, now_wall=NOW, boot_wall=NOW - 3600)
    touched = {f.container for f in det.findings} | set(det.unrecognized)
    assert not any(n.endswith(other) for n in touched if n)
    # The other house's decoder under the decoder prefix is no tampering here.
    assert not [f for f in det.findings if f.cls == TAMPER]


def test_another_houses_container_under_a_name_this_house_expects_is_not_judged() -> None:
    """Even a foreign-labelled container wearing an adopted bare name is
    left alone: the guard says ours is missing, never "tampered"."""
    dn.set_for_tests(HOUSE_A, FH_ADOPTED)
    exp = ExpectedSet(house=SFX_A)
    exp.add([tor_expectation(running=True, image_id="sha256:" + "4" * 64)])
    v = _house_view({"domovoi-tor": SFX_B})
    det = detect(exp, v, now_wall=NOW, boot_wall=NOW - 3600)
    assert [(f.kind, f.container) for f in det.findings] == [("missing", "domovoi-tor")]


def test_docker_ps_reads_the_house_label() -> None:
    listed = _listed_ps([{"id": "a" * 64, "name": "domovoi-tor-1a2b3c4d", "house": SFX_A},
                         {"id": "b" * 64, "name": "domovoi-tor"}])
    assert listed["domovoi-tor-1a2b3c4d"].house == SFX_A
    assert listed["domovoi-tor"].house == ""


# ─── plugins ──────────────────────────────────────────────────────────────

ROMM = ["domovoi-romm", "domovoi-romm-resources", "domovoi-romm-redis-data", "domovoi-romm-db-data"]


def _ctx(slug: str = "romm"):
    from domovoi.plugins_runtime.loader import PluginContext

    return PluginContext(slug, object())


@requires_db
async def test_adopt_legacy_is_recorded_once_per_group(db_session) -> None:
    await dn.load()
    ctx = _ctx()
    assert ctx.legacy_decision("romm") is None
    assert await ctx.adopt_legacy(ROMM, True, group="romm") is True
    # A later call (another boot, a confused check) can't undo it.
    assert await ctx.adopt_legacy(ROMM, False, group="romm") is True
    dn.reset_for_tests()
    await dn.load()                                   # the next boot reads it back
    assert ctx.legacy_decision("romm") is True
    assert [ctx.docker_name(b) for b in ROMM] == ROMM
    async with dn._session() as s:
        rows = (await s.execute(text(
            "SELECT owner, grp, adopted FROM docker_adoptions"))).all()
    assert [tuple(r) for r in rows] == [("plugin:romm", "romm", True)]


@requires_db
async def test_a_declined_group_is_suffixed_and_its_bare_names_are_not_ours(db_session) -> None:
    sfx = await dn.load()
    ctx = _ctx()
    assert await ctx.adopt_legacy(ROMM, False, group="romm") is False
    assert ctx.docker_name("domovoi-romm") == f"domovoi-romm-{sfx}"
    assert ctx.docker_labels() == {"org.domovoi.house": sfx}
    assert not ctx.docker_owned("domovoi-romm", {})


def _uninstall_hook(ctx, docker: dict[str, dict[str, str]], removed: list[str]):
    """What a plugin's on_uninstall does with ctx.docker_owned: remove only
    what is this house's."""
    async def on_uninstall(data: str) -> None:
        for name, labels in docker.items():
            if ctx.docker_owned(name, labels):
                removed.append(name)
    return on_uninstall


@pytest.mark.parametrize("data", ["keep", "purge"])
async def test_uninstall_and_purge_remove_only_own_or_adopted_objects(data) -> None:
    dn.set_for_tests(HOUSE_A, {("plugin:romm", "romm"): (True, ("domovoi-romm-db-data",))})
    ctx = _ctx()
    docker = {
        f"domovoi-romm-{SFX_A}": {dn.HOUSE_LABEL: SFX_A},       # this house's
        "domovoi-romm-db-data": {},                              # adopted, unlabelled
        f"domovoi-romm-{SFX_B}": {dn.HOUSE_LABEL: SFX_B},       # the other house's
        "domovoi-romm": {},                                      # bare, never adopted
        "domovoi-romm-resources": {dn.HOUSE_LABEL: SFX_B},       # same base, other house
    }
    removed: list[str] = []
    await _uninstall_hook(ctx, docker, removed)(data)
    assert sorted(removed) == sorted([f"domovoi-romm-{SFX_A}", "domovoi-romm-db-data"])


@pytest.mark.parametrize("data", ["keep", "purge"])
async def test_purge_forgets_the_plugins_decisions_and_keep_does_not(runtime, monkeypatch,
                                                                     tmp_path, data) -> None:
    from domovoi.plugins_runtime import installer
    from domovoi.tests.test_plugin_uninstall_ownership import _Row

    forgotten: list[str] = []

    async def forget(owner, session_factory=None):
        forgotten.append(owner)

    monkeypatch.setattr(dn, "forget_owner", forget)
    src = tmp_path / "work"
    src.mkdir()
    runtime["row"] = _Row(slug="romm", install_dir=str(src), install_source="dev")
    await installer.uninstall_plugin("romm", data=data)
    assert forgotten == (["plugin:romm"] if data == "purge" else [])


def test_the_guard_expects_the_plugins_names() -> None:
    manifest = {"containers": [{"id": "server", "name": "domovoi-romm", "image": "rommapp/romm:4"}]}
    # An older plugin (no decision): its bare manifest name, as before.
    dn.set_for_tests(HOUSE_A)
    assert declared_containers(manifest, "romm")[0].name == "domovoi-romm"
    # Adopted: still the bare name.
    dn.set_for_tests(HOUSE_A, {("plugin:romm", "romm"): (True, tuple(ROMM))})
    assert declared_containers(manifest, "romm")[0].name == "domovoi-romm"
    # Declined (a fresh install of a 1.27 plugin): the suffixed name.
    dn.set_for_tests(HOUSE_A, {("plugin:romm", "romm"): (False, tuple(ROMM))})
    assert declared_containers(manifest, "romm")[0].name == f"domovoi-romm-{SFX_A}"


async def test_an_old_plugin_without_the_new_sdk_calls_keeps_working() -> None:
    """A plugin written before SDK 1.27 never calls docker_name: its
    manifest's bare names are what the guard expects, on a house with an
    identity, and its resolver's own name is believed as before."""
    from domovoi.sdk import ContainerExpectation

    dn.set_for_tests(HOUSE_A)
    manifest = {"containers": [{"id": "server", "name": "domovoi-jellyfin",
                                "image": "jellyfin/jellyfin:10"}]}

    class Row:
        slug, name, enabled, status = "jellyfin", "Jellyfin", True, "ok"

    Row.manifest = manifest

    class Ctx:
        containers = {"server": lambda: ContainerExpectation(name="domovoi-jellyfin",
                                                             image="jellyfin/jellyfin:10")}

    class Loaded:
        context = Ctx()

    expected, names, _ = await plugin_expectations([Row()], {"jellyfin": Loaded()})
    assert [e.name for e in expected] == ["domovoi-jellyfin"] and "domovoi-jellyfin" in names
    assert expected[0].state == RUNNING

    # The same plugin on a core before 1.27 would check hasattr; on this
    # core the context offers the calls, and not calling them changes
    # nothing above.
    ctx = _ctx("jellyfin")
    assert hasattr(ctx, "docker_name") and hasattr(ctx, "adopt_legacy")


# ─── boot order ───────────────────────────────────────────────────────────

def test_the_house_knows_its_names_before_anything_makes_a_container() -> None:
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    boot = src.index("await docker_names.boot(")
    for later in ("await warm_known_rooms()", "_friend_houses.schedule_reconcile()",
                  "await LOADER.discover_and_load_all()"):
        assert boot < src.index(later), later


def test_uuid_helpers() -> None:
    dn.set_for_tests(str(uuid.UUID(HOUSE_A)))
    assert dn.suffix() == SFX_A and dn.instance_id() == HOUSE_A


async def test_r24_a_tor_container_with_a_restart_policy_is_made_again_without_one(monkeypatch, tmp_path) -> None:
    """An older Domovoi made Tor with ``--restart on-failure:5``, and Docker
    brought it back by itself after a host reboot (Testing r24). Such a
    container is made again, with no restart policy."""
    from domovoi.friend_houses import tor_runtime as rt

    dn.set_for_tests(HOUSE_A, FH_ADOPTED)
    docker = _FakeTorDocker(exists=True, policy="on-failure")
    monkeypatch.setattr(rt, "_docker", docker)
    monkeypatch.setattr(rt, "ensure_image", _no_image)
    monkeypatch.setattr(rt, "ensure_network", _no_network)
    assert await rt.image_current() is False  # so a boot finding it running starts it afresh
    docker.calls.clear()
    await rt.start(data=tmp_path / "d", run=tmp_path / "r")
    assert ("rm", "-f", "domovoi-tor") in docker.calls
    run = [c for c in docker.calls if c[0] == "run"][0]
    assert "--restart" not in run
