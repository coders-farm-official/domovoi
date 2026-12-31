"""Room players stream without song tags, and houses that already have
rooms get the new settings once (2026-11-17).

MPD 0.23.12's httpd output swaps its metadata page at every song change
without its lock while a newly connecting listener copies it (fixed
upstream in October 2026, "httpd: add missing mutex lock"); the rooms'
speakers reconnect after every voice turn. ``tags "no"`` on that output
means MPD never sends it a tag, so the racy code never runs.

mpd.conf is mounted when a room's container is created, so every container
carries a fingerprint of the file it was made with
(``mpd_provisioner.CONF_LABEL``). The core's start makes again a room whose
fingerprint differs while it is not playing; a playing room waits for the
playback sweeper, which makes it again once it stops. Docker is a fake
throughout; no database.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from domovoi import mpd_provisioner
from domovoi.container_guard import holds
from domovoi.container_guard.detect import detect
from domovoi.container_guard.expected import ExpectedSet, mpd_expectations
from domovoi.container_guard.model import DockerView, Listed, Observed

CONF = Path(mpd_provisioner.__file__).resolve().parent / "mpd.conf"
MPD_ID = "sha256:" + "a" * 64
NAME = "domovoi-mpd-office"
MOUNTS = (("/var/lib/docker/volumes/domovoi-mpd-office-data/_data", "/var/lib/mpd"),
          ("/srv/media/music", "/music"), ("/opt/domovoi/domovoi/mpd.conf", "/etc/mpd.conf"))


def _blocks(conf: str) -> list[dict[str, str]]:
    """Each ``audio_output { ... }`` block as {key: value}, comments out."""
    out = []
    for body in re.findall(r"audio_output\s*\{(.*?)\}", conf, re.S):
        kv = {}
        for line in body.splitlines():
            line = line.split("#", 1)[0].strip()
            m = re.match(r'(\w+)\s+"([^"]*)"', line)
            if m:
                assert m.group(1) not in kv, f"{m.group(1)} set twice"
                kv[m.group(1)] = m.group(2)
        out.append(kv)
    return out


# ─── the setting ──────────────────────────────────────────────────────────

def test_the_stream_output_sends_no_tags() -> None:
    (httpd,) = [b for b in _blocks(CONF.read_text(encoding="utf-8")) if b.get("type") == "httpd"]
    assert httpd["tags"] == "no"
    # The lame encoder embeds no tags of its own: with tags on, MPD would
    # take the Icy-Metadata path, whose page swap is the race.
    assert httpd["encoder"] == "lame" and httpd["always_on"] == "yes"


def test_the_fingerprint_follows_the_file_and_ignores_line_endings(monkeypatch, tmp_path) -> None:
    a = tmp_path / "a.conf"
    a.write_bytes(b'tags "no"\n')
    monkeypatch.setattr(mpd_provisioner, "_MPD_CONF", a)
    fp = mpd_provisioner.conf_fingerprint()
    a.write_bytes(b'tags "no"\r\n')
    assert mpd_provisioner.conf_fingerprint() == fp
    a.write_bytes(b'tags "yes"\n')
    assert mpd_provisioner.conf_fingerprint() != fp


# ─── a fake Docker ────────────────────────────────────────────────────────

def player(cid: str = "old", *, label: str | None = None, status: str = "running", **kw) -> Observed:
    base = dict(id=cid, name=NAME, status=status, running=status == "running",
                config_image="domovoi-mpd:latest", image_id=MPD_ID, mounts=MOUNTS,
                restart_policy="unless-stopped",
                labels={} if label is None else {mpd_provisioner.CONF_LABEL: label})
    base.update(kw)
    return Observed(**base)


class FakeDocker:
    """One room's container, every docker call recorded."""

    def __init__(self, monkeypatch, tmp_path, *, label: str | None = "", status: str = "running",
                 playing: bool | None = False) -> None:
        self.obs: Observed | None = player(label=label or None, status=status) \
            if label is not None else None
        self.labels_unreadable = False
        self.calls: list[tuple[str, ...]] = []
        self.handed: list[tuple[str, ...]] = []
        self.playing = playing
        self.after: list[str | None] = []
        self.frozen: str | None = None
        self.trusted = {MPD_ID}
        self.n = 0
        monkeypatch.setattr(mpd_provisioner, "_run_docker", self.run)
        monkeypatch.setattr(mpd_provisioner, "_inspect_room", self.inspect)
        monkeypatch.setattr(mpd_provisioner, "_room_playing", self.is_playing)
        monkeypatch.setattr(mpd_provisioner, "_after_start", self.after_start)
        monkeypatch.setattr(mpd_provisioner, "frozen_by", self.frozen_by)
        monkeypatch.setattr(mpd_provisioner, "_trusted_image_ids", self.trusted_ids)
        monkeypatch.setattr(mpd_provisioner.settings, "podcasts_dir", str(tmp_path / "none1"))
        monkeypatch.setattr(mpd_provisioner.settings, "audiobooks_dir", str(tmp_path / "none2"))

    def verbs(self) -> list[str]:
        return [c[0] if c[0] != "inspect" else "inspect" for c in self.calls
                if c[0] in ("stop", "rm", "run", "start")]

    async def run(self, *args: str, timeout: float = 60.0):
        if args[:2] == ("run", "--rm"):
            # The data volume handed to the player's account before each
            # container is made (R7-SUPPLY2-3): kept apart from the verbs.
            self.handed.append(args)
            return 0, "", ""
        self.calls.append(args)
        if args[0] == "inspect":
            if self.obs is None:
                return 1, "", "Error: No such object"
            fmt = args[2]
            if fmt == "{{.State.Status}}":
                return 0, self.obs.status + "\n", ""
            if fmt == "{{json .HostConfig.PortBindings}}":
                return 0, '{"6600/tcp":[{"HostIp":"127.0.0.1","HostPort":"6650"}]}\n', ""
            if fmt == "{{json .Config.Labels}}":
                if self.labels_unreadable:
                    return 1, "", "daemon unhappy"
                import json
                return 0, json.dumps(self.obs.labels or None) + "\n", ""
            return 0, "\n", ""
        if args[0] == "stop":
            assert self.obs is not None
            self.obs = player(self.obs.id, label=self.obs.labels.get(mpd_provisioner.CONF_LABEL),
                              status="exited")
            return 0, NAME + "\n", ""
        if args[0] == "rm":
            self.obs = None
            return 0, NAME + "\n", ""
        if args[0] == "run":
            label = args[args.index("--label") + 1].split("=", 1)[1]
            self.n += 1
            self.obs = player(f"new{self.n}", label=label)
            return 0, "id\n", ""
        if args[0] == "start":
            assert self.obs is not None
            self.obs = player(self.obs.id, label=self.obs.labels.get(mpd_provisioner.CONF_LABEL))
            return 0, "", ""
        raise AssertionError(args)

    async def inspect(self, target: str):
        return self.obs

    async def is_playing(self, control_port: int):
        return self.playing

    async def after_start(self, room_id, control_port):
        self.after.append(room_id)

    async def frozen_by(self):
        return self.frozen

    async def trusted_ids(self):
        return set(self.trusted)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    # The quiet period has its own test; elsewhere a quiet look is enough.
    monkeypatch.setattr(mpd_provisioner, "CONF_QUIET_SEC", 0.0)
    mpd_provisioner.reset_self_heal()
    holds.clear()
    yield
    mpd_provisioner.reset_self_heal()
    holds.clear()


async def ensure(tmp_path, **kw) -> None:
    await mpd_provisioner._ensure_container(
        name=NAME, image="domovoi-mpd:latest", control_port=6650, http_port=8050,
        music_dir=str(tmp_path), volume_name="domovoi-mpd-office-data", room_id="office",
        check_conf=True, **kw)


def _run_args(docker: FakeDocker) -> tuple[str, ...]:
    (run,) = [c for c in docker.calls if c[0] == "run"]
    return run


# ─── the container is labelled with what it was made with ─────────────────

async def test_a_new_room_carries_today_s_fingerprint(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label=None)
    await ensure(tmp_path)
    run = _run_args(docker)
    assert run[run.index("--label") + 1] == (
        f"{mpd_provisioner.CONF_LABEL}={mpd_provisioner.conf_fingerprint()}")
    # Its data volume was handed to the account it runs as first.
    assert [h[h.index("-v") + 1] for h in docker.handed] == ["domovoi-mpd-office-data:/var/lib/mpd"]
    assert run[run.index("--user") + 1] == mpd_provisioner.run_user()


# ─── an older mpd.conf ────────────────────────────────────────────────────

async def test_an_idle_room_on_an_older_conf_is_made_again_keeping_its_volume(
        monkeypatch, tmp_path, caplog) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="0123456789abcdef")
    with caplog.at_level(logging.WARNING, logger="domovoi.mpd_provisioner"):
        await ensure(tmp_path)
    # Stopped politely first (MPD writes its state file: the queue and the
    # place), then removed, then made again.
    assert docker.verbs() == ["stop", "rm", "run"]
    (stop,) = [c for c in docker.calls if c[0] == "stop"]
    assert stop[1] == "-t" and int(stop[2]) >= 10
    run = _run_args(docker)
    # The same named data volume: state file, database, playlists.
    assert "domovoi-mpd-office-data:/var/lib/mpd" in run
    assert run[run.index("--name") + 1] == NAME
    assert docker.obs.labels[mpd_provisioner.CONF_LABEL] == mpd_provisioner.conf_fingerprint()
    assert docker.after == ["office"]
    assert mpd_provisioner.conf_pending() == {}
    lines = [r.getMessage() for r in caplog.records if "room=office" in r.getMessage()]
    assert len(lines) == 1 and "made again with the new mpd.conf" in lines[0]


async def test_a_room_from_before_the_label_is_made_again(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="")       # no label at all
    await ensure(tmp_path)
    assert docker.verbs() == ["stop", "rm", "run"]


async def test_a_paused_room_counts_as_idle(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old", playing=False)
    await ensure(tmp_path)
    assert docker.verbs() == ["stop", "rm", "run"]


async def test_a_playing_room_is_left_alone_and_done_once_it_stops(monkeypatch, tmp_path, caplog) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old", playing=True)
    with caplog.at_level(logging.WARNING, logger="domovoi.mpd_provisioner"):
        await ensure(tmp_path)
        assert docker.verbs() == []                       # the music plays on
        assert mpd_provisioner.conf_pending() == {"office": (6650, 8050, NAME)}
        # The sweeper's ticks while it still plays: nothing.
        assert await mpd_provisioner.retry_conf_pending() is None
        assert await mpd_provisioner.retry_conf_pending() is None
        assert docker.verbs() == []
        docker.playing = False                             # the queue ran out
        assert await mpd_provisioner.retry_conf_pending() == "office"
    assert docker.verbs() == ["stop", "rm", "run"]
    assert mpd_provisioner.conf_pending() == {}
    assert await mpd_provisioner.retry_conf_pending() is None
    msgs = [r.getMessage() for r in caplog.records if "room=office" in r.getMessage()]
    # "made again once ...", once an hour "isn't updated yet" (for Health's
    # recent problems) while it plays, then "made again".
    assert len(msgs) == 3, msgs
    assert "once it stops playing" in msgs[0]
    assert "isn't updated yet: it is playing" in msgs[1]


async def test_a_room_that_never_goes_quiet_is_made_again_after_the_deadline(
        monkeypatch, tmp_path, caplog) -> None:
    """A room that always plays would keep an older mpd.conf (and the
    player's older run arguments, R7-SUPPLY2-3) for ever: past
    CONF_DEADLINE_SEC since it was first left for later, the sweeper makes
    it again while it plays (its music stops once)."""
    docker = FakeDocker(monkeypatch, tmp_path, label="old", playing=True)
    await ensure(tmp_path)
    assert docker.verbs() == [] and "office" in mpd_provisioner.conf_pending()
    mpd_provisioner._WARNED_AT.pop("conf-wait:office", None)
    with caplog.at_level(logging.WARNING, logger="domovoi.mpd_provisioner"):
        assert await mpd_provisioner.retry_conf_pending() is None      # before the deadline
    # Not silent while it waits: a line for Health's recent problems.
    assert any("isn't updated yet: it is playing" in r.getMessage() and "6 hour" in r.getMessage()
               for r in caplog.records)
    mpd_provisioner._conf_pending_since["office"] -= mpd_provisioner.CONF_DEADLINE_SEC + 1
    with caplog.at_level(logging.WARNING, logger="domovoi.mpd_provisioner"):
        assert await mpd_provisioner.retry_conf_pending() == "office"
    assert docker.verbs() == ["stop", "rm", "run"]
    assert mpd_provisioner.conf_pending() == {} and mpd_provisioner._conf_pending_since == {}
    assert any("its music stops once" in r.getMessage() for r in caplog.records)


# ─── the stream port goes IPv4 only ───────────────────────────────────────


@pytest.mark.parametrize(("port", "published"), [
    (8050, "0.0.0.0:8050:8001"), (8099, "0.0.0.0:8099:8001"),
])
def test_the_stream_is_published_on_ipv4_only(port, published) -> None:
    assert mpd_provisioner.stream_publish(port) == published


async def test_a_new_room_keeps_a_bounded_log(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label=None)
    await ensure(tmp_path)
    run = _run_args(docker)
    assert "json-file" == run[run.index("--log-driver") + 1]
    assert [run[i + 1] for i, a in enumerate(run) if a == "--log-opt"] == ["max-size=10m", "max-file=3"]


@pytest.mark.parametrize("shape", mpd_provisioner.WAITS_FOR_QUIET_FROM)
async def test_a_playing_room_is_never_cut_off_for_the_log_cap(monkeypatch, tmp_path, shape) -> None:
    """A player made before the log cap waits for its room to go quiet,
    however long that takes."""
    docker = FakeDocker(monkeypatch, tmp_path, label=mpd_provisioner.conf_fingerprint(shape),
                        playing=True)
    await ensure(tmp_path)
    mpd_provisioner._conf_pending_since["office"] -= mpd_provisioner.CONF_DEADLINE_SEC * 3
    assert await mpd_provisioner.retry_conf_pending() is None
    assert docker.verbs() == []


async def test_a_new_room_publishes_its_stream_on_ipv4_only(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label=None)
    await ensure(tmp_path)
    run = _run_args(docker)
    assert [run[i + 1] for i, a in enumerate(run) if a == "-p"] == [
        "127.0.0.1:6650:6600", "0.0.0.0:8050:8001"]


def _before_this_change() -> str:
    return mpd_provisioner.conf_fingerprint(mpd_provisioner.WAITS_FOR_QUIET_FROM[0])


async def test_a_quiet_room_is_made_again_for_the_new_port(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label=_before_this_change())
    await ensure(tmp_path)
    assert docker.verbs() == ["stop", "rm", "run"]


async def test_a_playing_room_is_never_cut_off_for_the_new_port(
        monkeypatch, tmp_path, caplog) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label=_before_this_change(), playing=True)
    await ensure(tmp_path)
    mpd_provisioner._conf_pending_since["office"] -= mpd_provisioner.CONF_DEADLINE_SEC * 3
    mpd_provisioner._WARNED_AT.pop("conf-wait:office", None)
    with caplog.at_level(logging.WARNING, logger="domovoi.mpd_provisioner"):
        assert await mpd_provisioner.retry_conf_pending() is None
    await ensure(tmp_path, conf_overdue=True)
    assert docker.verbs() == [] and "office" in mpd_provisioner.conf_pending()
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "isn't updated yet" in said and "at the latest" not in said
    docker.playing = False                                # it stops
    assert await mpd_provisioner.retry_conf_pending() == "office"
    assert docker.verbs() == ["stop", "rm", "run"]


async def test_a_player_that_cannot_be_asked_is_not_cut_off_either(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label=_before_this_change(), playing=None)
    await ensure(tmp_path)
    mpd_provisioner._conf_pending_since["office"] -= mpd_provisioner.CONF_DEADLINE_SEC + 1
    assert await mpd_provisioner.retry_conf_pending() is None
    assert docker.verbs() == []


@pytest.mark.parametrize(("label", "queued"), [("old", True), (None, False)])
async def test_a_player_the_warm_missed_is_queued(monkeypatch, tmp_path, label, queued) -> None:
    docker = FakeDocker(monkeypatch, tmp_path,
                        label=label or mpd_provisioner.conf_fingerprint())
    await mpd_provisioner._queue_if_older("office", 6650, 8050, NAME)
    assert ("office" in mpd_provisioner.conf_pending()) is queued
    assert docker.verbs() == []


@pytest.mark.parametrize("why", ["not one Domovoi made", "stopped", "frozen"])
async def test_the_sweeper_holds_and_starts_nothing_it_will_not_remake(
        monkeypatch, tmp_path, why) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old", playing=False)
    monkeypatch.setattr(mpd_provisioner, "_conf_refused", {})
    mpd_provisioner._conf_pending["office"] = (6650, 8050, NAME)
    mpd_provisioner._conf_pending_since["office"] = -mpd_provisioner.CONF_DEADLINE_SEC
    monkeypatch.setattr(mpd_provisioner, "CONF_QUIET_SEC", 0.0)
    if why == "stopped":
        docker.obs = player(label="old", status="exited")
    elif why == "frozen":
        docker.frozen = "a tamper incident"
    else:
        docker.trusted = set()
    for _ in range(3):
        assert await mpd_provisioner.retry_conf_pending() is None
    assert docker.verbs() == []
    assert mpd_provisioner.room_busy("office") is None
    refused = why == "not one Domovoi made"
    assert ("office" in mpd_provisioner.conf_pending()) is not refused
    if refused:
        await mpd_provisioner._queue_if_older("office", 6650, 8050, NAME)
        assert mpd_provisioner.conf_pending() == {}


async def test_a_player_nothing_judged_is_found_later(monkeypatch, tmp_path) -> None:
    from domovoi.clients import mpd as mpd_module

    docker = FakeDocker(monkeypatch, tmp_path, label="old")
    monkeypatch.setattr(mpd_provisioner, "_older_scan_at", None)
    monkeypatch.setattr(mpd_module, "_room_ports", {"office": (6650, 8050)})
    monkeypatch.setattr(mpd_provisioner, "_room_containers", {"office": NAME})
    await mpd_provisioner.queue_older_players(now=1000.0)          # starts the clock
    await mpd_provisioner.queue_older_players(now=1010.0)
    assert mpd_provisioner.conf_pending() == {}
    await mpd_provisioner.queue_older_players(now=1001.0 + mpd_provisioner.OLDER_SCAN_SEC)
    assert mpd_provisioner.conf_pending() == {"office": (6650, 8050, NAME)}
    assert docker.verbs() == []


async def test_the_deadline_never_overrides_a_freeze(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old", playing=True)
    await ensure(tmp_path)
    docker.frozen = "a tamper incident"
    mpd_provisioner._conf_pending_since["office"] -= mpd_provisioner.CONF_DEADLINE_SEC + 1
    assert await mpd_provisioner.retry_conf_pending() is None
    assert docker.verbs() == []


async def test_the_sweeper_waits_for_a_minute_of_quiet(monkeypatch, tmp_path) -> None:
    """A play starts paused until the speaker is ready, and a pause may be
    resumed: a room is made again only once it has been quiet a while."""
    monkeypatch.setattr(mpd_provisioner, "CONF_QUIET_SEC", 60.0)
    docker = FakeDocker(monkeypatch, tmp_path, label="old", playing=True)
    await ensure(tmp_path)
    docker.playing = False
    assert await mpd_provisioner.retry_conf_pending() is None      # quiet starts now
    mpd_provisioner._conf_quiet_since["office"] -= 30
    assert await mpd_provisioner.retry_conf_pending() is None      # 30 s: not yet
    docker.playing = True                                          # resumed
    assert await mpd_provisioner.retry_conf_pending() is None
    assert "office" not in mpd_provisioner._conf_quiet_since       # the clock starts over
    docker.playing = False
    assert await mpd_provisioner.retry_conf_pending() is None
    mpd_provisioner._conf_quiet_since["office"] -= 61
    assert await mpd_provisioner.retry_conf_pending() == "office"
    assert docker.verbs() == ["stop", "rm", "run"]
    assert mpd_provisioner._conf_quiet_since == {}


async def test_a_room_whose_player_can_t_say_is_left_for_later(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old", playing=None)
    await ensure(tmp_path)
    assert docker.verbs() == [] and "office" in mpd_provisioner.conf_pending()


async def test_a_stopped_container_on_an_older_conf_is_made_again_without_asking(
        monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old", status="exited", playing=None)
    await ensure(tmp_path)
    assert docker.verbs() == ["stop", "rm", "run"]


async def test_today_s_fingerprint_changes_nothing(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label=mpd_provisioner.conf_fingerprint(), playing=False)
    await ensure(tmp_path)
    assert docker.verbs() == [] and docker.after == []
    assert mpd_provisioner.conf_pending() == {}


async def test_labels_docker_can_t_read_change_nothing(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old")
    docker.labels_unreadable = True
    await ensure(tmp_path)
    assert docker.verbs() == [] and mpd_provisioner.conf_pending() == {}


async def test_without_check_conf_a_running_room_is_never_touched(monkeypatch, tmp_path) -> None:
    """The on-demand paths (a satellite connecting, a heal) leave it be."""
    docker = FakeDocker(monkeypatch, tmp_path, label="old")
    await mpd_provisioner._ensure_container(
        name=NAME, image="domovoi-mpd:latest", control_port=6650, http_port=8050,
        music_dir=str(tmp_path), volume_name="domovoi-mpd-office-data", room_id="office")
    assert docker.verbs() == []


async def test_nothing_is_made_again_while_frozen(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old")
    docker.frozen = "incident #3"
    await ensure(tmp_path)
    assert docker.verbs() == [] and "office" in mpd_provisioner.conf_pending()
    docker.frozen = None
    assert await mpd_provisioner.retry_conf_pending() == "office"


async def test_a_container_that_isn_t_domovoi_s_player_is_never_touched(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old")
    docker.trusted = {"sha256:" + "b" * 64}           # another image under the room's name
    await ensure(tmp_path)
    assert docker.verbs() == [] and mpd_provisioner.conf_pending() == {}


async def test_a_held_room_waits(monkeypatch, tmp_path) -> None:
    docker = FakeDocker(monkeypatch, tmp_path, label="old", playing=True)
    await ensure(tmp_path)
    docker.playing = False
    with holds.holding("room:office", "being removed", settle_sec=0):
        assert await mpd_provisioner.retry_conf_pending() is None
    assert docker.verbs() == []


async def test_the_sweeper_makes_one_room_again_per_tick(monkeypatch, tmp_path) -> None:
    FakeDocker(monkeypatch, tmp_path, label="old", playing=False)
    done: list[str] = []

    async def fake_ensure(**kw):
        mpd_provisioner._conf_pending.pop(kw["room_id"], None)
        done.append(kw["room_id"])

    monkeypatch.setattr(mpd_provisioner, "_ensure_container", fake_ensure)
    mpd_provisioner._conf_pending.update({"a": (6650, 8050, NAME), "b": (6651, 8051, NAME)})
    assert await mpd_provisioner.retry_conf_pending() == "a"
    assert done == ["a"] and list(mpd_provisioner.conf_pending()) == ["b"]
    assert await mpd_provisioner.retry_conf_pending() == "b"


async def test_the_sweeper_tick_asks_for_the_retry(monkeypatch) -> None:
    from domovoi import music_groups
    from domovoi.workers.playback_state_sweeper import PlaybackStateSweeper

    asked: list[bool] = []

    async def retry():
        asked.append(True)

    async def upkeep(_app):
        return None

    monkeypatch.setattr(mpd_provisioner, "retry_conf_pending", retry)
    monkeypatch.setattr(music_groups, "upkeep", upkeep)
    sweeper = PlaybackStateSweeper(app=None)

    async def nothing(*_a, **_k):
        return 0

    monkeypatch.setattr(sweeper, "_sweep_stamps", nothing)
    monkeypatch.setattr(sweeper, "_sweep_pi_music", nothing)
    await sweeper.tick()
    assert asked == [True]


async def test_retiring_a_room_forgets_its_pending_recreate(monkeypatch) -> None:
    mpd_provisioner._conf_pending["office"] = (6650, 8050, NAME)

    async def gone(_name):
        return None

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *_a, **_k):
            class R:
                rowcount = 1
            return R()

    import domovoi.db.session as db_session

    monkeypatch.setattr(mpd_provisioner, "_container_state", gone)
    monkeypatch.setattr(db_session, "session_scope", lambda: Session())
    await mpd_provisioner.remove_room("office")
    assert mpd_provisioner.conf_pending() == {}


# ─── the container guard ──────────────────────────────────────────────────

def _view(*observed: Observed) -> DockerView:
    view = DockerView(ok=True)
    for o in observed:
        view.listed[o.name] = Listed(id=o.id, name=o.name)
        view.containers[o.name] = o
    return view


def _expected() -> ExpectedSet:
    exp = ExpectedSet()
    exp.add(mpd_expectations([("office", NAME)], tag_ref="domovoi-mpd:latest", image_id=MPD_ID,
                             warm_done=True))
    return exp


def test_the_guard_holds_the_room_while_it_is_made_again() -> None:
    with holds.holding("room:office", "being made again with the new mpd.conf", settle_sec=60.0):
        det = detect(_expected(), _view(), now_wall=1.8e9, boot_wall=0.0)
    assert det.findings == [] and NAME in det.held


def test_the_guard_accepts_the_container_made_again() -> None:
    """A new ID, the new label, the same name, image, mounts and restart
    policy: the room's player, nothing to report; and the self-heal would
    still start it (room_player_problem)."""
    made_again = player("new1", label=mpd_provisioner.conf_fingerprint())
    det = detect(_expected(), _view(made_again), now_wall=1.8e9, boot_wall=0.0)
    assert det.findings == [] and NAME in det.evaluated
    assert mpd_provisioner.room_player_problem(made_again, {MPD_ID}) is None
