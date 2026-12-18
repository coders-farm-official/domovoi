"""Every detection rule of the container guard (domovoi/container_guard/
detect.py), and the Docker CLI parsing it rests on. Pure: no Docker, no
database."""

from __future__ import annotations

import json

import pytest

from domovoi.container_guard.detect import (
    DOCKER_KEY,
    RESTART_LOOP_COUNT,
    RestartMemory,
    detect,
    image_matches,
)
from domovoi.container_guard.docker_cli import Claimer, parse_inspect, parse_ps
from domovoi.container_guard.expected import ExpectedSet
from domovoi.container_guard.model import (
    FAILURE,
    KNOWN,
    ONESHOT,
    RUNNING,
    STOPPED,
    TAMPER,
    DockerView,
    Expected,
    Listed,
    Observed,
)

D_PG = "sha256:" + "1" * 64
D_OTHER = "sha256:" + "2" * 64
MPD_ID = "sha256:" + "3" * 64
NOW = 1_800_000_000.0
BOOT = NOW - 3600


def pg(**kw) -> Expected:
    base = dict(name="domovoi-postgres", owner="core", role="postgres", label="the database",
                state=RUNNING, required=True, image_ref=f"postgres:16@{D_PG}",
                image_digests=frozenset({D_PG}), compose_service="postgres")
    base.update(kw)
    return Expected(**base)


def obs(name="domovoi-postgres", **kw) -> Observed:
    base = dict(id="c" * 64, name=name, status="running", running=True,
                config_image=f"postgres:16@{D_PG}", image_id=D_PG)
    base.update(kw)
    return Observed(**base)


def view(*observed: Observed, extra_listed=(), **kw) -> DockerView:
    v = DockerView(ok=True, **kw)
    for o in observed:
        v.listed[o.name] = Listed(id=o.id, name=o.name, compose_project=o.labels.get("p", ""),
                                  compose_service=o.labels.get("s", ""))
        v.containers[o.name] = o
    for listed in extra_listed:
        v.listed[listed.name] = listed
    return v


def expected(*items: Expected, **kw) -> ExpectedSet:
    e = ExpectedSet(**kw)
    e.add(items)
    return e


def run(exp, v, memory=None):
    return detect(exp, v, now_wall=NOW, boot_wall=BOOT, memory=memory)


def kinds(det):
    return sorted((f.cls, f.kind, f.container) for f in det.findings)


# ─── healthy ──────────────────────────────────────────────────────────────

def test_a_healthy_set_finds_nothing() -> None:
    det = run(expected(pg()), view(obs(health="healthy")))
    assert det.findings == [] and det.evaluated == {"domovoi-postgres"} and det.daemon_ok


# ─── F1 daemon ────────────────────────────────────────────────────────────

def test_f1_docker_not_answering_is_one_finding() -> None:
    det = run(expected(pg()), DockerView(ok=False, error="Cannot connect to the Docker daemon"))
    assert kinds(det) == [(FAILURE, "daemon", None)]
    (f,) = det.findings
    assert f.key == DOCKER_KEY and f.severity == "error" and not det.evaluated


def test_f1_needs_something_expected_and_docker_installed() -> None:
    known_only = expected(pg(state=KNOWN))
    assert run(known_only, DockerView(ok=False, error="x")).findings == []
    assert run(expected(pg()), DockerView(ok=False, cli_missing=True, error="x")).findings == []


def test_f1_is_amber_when_only_optional_containers_are_expected() -> None:
    det = run(expected(pg(required=False)), DockerView(ok=False, error="x"))
    assert det.findings[0].severity == "warn"


# ─── F2-F5 ────────────────────────────────────────────────────────────────

def test_f2_missing() -> None:
    det = run(expected(pg()), view())
    (f,) = det.findings
    assert (f.cls, f.kind, f.key) == (FAILURE, "missing", "failure:domovoi-postgres")
    assert f.summary == "The database is not running: its container is missing."
    assert f.severity == "error"


def test_f3_stopped_names_the_exit_code() -> None:
    det = run(expected(pg()), view(obs(status="exited", running=False, exit_code=137)))
    (f,) = det.findings
    assert f.kind == "stopped" and "exit code 137" in f.summary
    assert f.found["status"] == "exited"


def test_f3_paused_counts_as_stopped() -> None:
    det = run(expected(pg()), view(obs(status="paused", paused=True)))
    assert det.findings[0].kind == "stopped" and "paused" in det.findings[0].summary


def test_f4_restarting_now() -> None:
    det = run(expected(pg()), view(obs(status="restarting", running=False, restarting=True)))
    assert det.findings[0].kind == "restarting"


def test_f4_a_crash_loop_counted_over_ten_minutes() -> None:
    memory = RestartMemory()
    exp = expected(pg())
    for i, count in enumerate([0, 1, 2]):
        det = detect(exp, view(obs(restart_count=count)), now_wall=NOW + i * 30, boot_wall=BOOT,
                     memory=memory)
        assert det.findings == []
    det = detect(exp, view(obs(restart_count=RESTART_LOOP_COUNT)), now_wall=NOW + 90,
                 boot_wall=BOOT, memory=memory)
    assert det.findings[0].kind == "restarting"
    # Ten quiet minutes later the loop has aged out of the window.
    det = detect(exp, view(obs(restart_count=RESTART_LOOP_COUNT)), now_wall=NOW + 90 + 601,
                 boot_wall=BOOT, memory=memory)
    assert det.findings == []


def test_f4_a_recreated_container_starts_a_fresh_count() -> None:
    memory = RestartMemory()
    exp = expected(pg())
    detect(exp, view(obs(restart_count=0)), now_wall=NOW, boot_wall=BOOT, memory=memory)
    det = detect(exp, view(obs(id="d" * 64, restart_count=5)), now_wall=NOW + 30, boot_wall=BOOT,
                 memory=memory)
    assert det.findings == []


def test_f5_unhealthy_but_not_starting() -> None:
    assert run(expected(pg()), view(obs(health="unhealthy"))).findings[0].kind == "unhealthy"
    assert run(expected(pg()), view(obs(health="starting"))).findings == []


def test_failure_rules_skip_stopped_and_known_expectations() -> None:
    for state in (STOPPED, KNOWN):
        assert run(expected(pg(state=state)), view()).findings == []


# ─── F6 one-shot ──────────────────────────────────────────────────────────

def flyway(**kw) -> Expected:
    return pg(name="domovoi-flyway", role="flyway", label="the database migrations",
              state=ONESHOT, required=False, compose_service="flyway", **kw)


def _iso(ts: float) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def test_f6_a_one_shot_that_exited_zero_or_is_gone_is_fine() -> None:
    assert run(expected(flyway()), view()).findings == []
    done = obs(name="domovoi-flyway", status="exited", running=False, exit_code=0,
               finished_at=_iso(BOOT - 10))
    assert run(expected(flyway()), view(done)).findings == []


def test_f6_a_recent_non_zero_exit_is_a_failure_an_old_one_history() -> None:
    recent = obs(name="domovoi-flyway", status="exited", running=False, exit_code=1,
                 finished_at=_iso(BOOT - 60))
    (f,) = run(expected(flyway()), view(recent)).findings
    assert (f.kind, f.severity) == ("oneshot_failed", "warn")
    old = obs(name="domovoi-flyway", status="exited", running=False, exit_code=1,
              finished_at=_iso(BOOT - 7200))
    assert run(expected(flyway()), view(old)).findings == []


# ─── holds ────────────────────────────────────────────────────────────────

def test_a_held_container_is_not_judged_at_all() -> None:
    swapped = obs(image_id=D_OTHER, config_image="evil:1", privileged=True)
    det = run(expected(pg(hold="the room is starting")), view(swapped))
    assert det.findings == [] and det.held == {"domovoi-postgres": "the room is starting"}
    assert "domovoi-postgres" not in det.evaluated


def test_listed_but_gone_before_inspect_is_no_data() -> None:
    v = view(extra_listed=[Listed(id="x", name="domovoi-postgres")])
    det = run(expected(pg()), v)
    assert det.findings == [] and det.evaluated == set()


# ─── T1 image ─────────────────────────────────────────────────────────────

def test_t1_a_different_image_under_a_digest_pin() -> None:
    det = run(expected(pg()), view(obs(image_id=D_OTHER, config_image="postgres:16")))
    (f,) = det.findings
    assert (f.cls, f.kind) == (TAMPER, "image")
    assert f.key == f"tamper:image:domovoi-postgres:{D_OTHER}"
    assert f.expected["digests"] == [D_PG] and f.found["image_id"] == D_OTHER
    assert f.summary == "The database is running a different image than the one Domovoi expects."


def test_t1_the_pin_matches_through_repo_digests_on_the_classic_store() -> None:
    config_id = "sha256:" + "9" * 64
    v = view(obs(image_id=config_id), repo_digests={config_id: (f"postgres@{D_PG}",)})
    assert run(expected(pg()), v).findings == []


def test_t1_a_stopped_expectation_still_checks_a_running_container() -> None:
    det = run(expected(pg(state=STOPPED)), view(obs(image_id=D_OTHER)))
    assert kinds(det) == [(TAMPER, "image", "domovoi-postgres")]
    # ...and a known one too (M4): nothing expected of it is no licence to
    # run another image.
    assert kinds(run(expected(pg(state=KNOWN)), view(obs(image_id=D_OTHER)))) == [
        (TAMPER, "image", "domovoi-postgres")]


def test_t1_a_stopped_container_s_image_is_not_judged() -> None:
    det = run(expected(pg(state=STOPPED)), view(obs(image_id=D_OTHER, running=False, status="exited")))
    assert det.findings == []


def test_t1_the_music_player_runs_the_image_the_core_built() -> None:
    mpd = Expected(name="domovoi-mpd-kitchen", owner="core", role="mpd", label="the music player for kitchen",
                   state=RUNNING, image_ref="domovoi-mpd:latest", image_id=MPD_ID)
    ok = obs(name="domovoi-mpd-kitchen", image_id=MPD_ID, config_image="domovoi-mpd:latest")
    assert run(expected(mpd), view(ok)).findings == []
    swapped = obs(name="domovoi-mpd-kitchen", image_id=D_OTHER, config_image="domovoi-mpd:latest")
    assert kinds(run(expected(mpd), view(swapped))) == [(TAMPER, "image", "domovoi-mpd-kitchen")]


def test_t1_a_tag_only_pin_compares_the_reference() -> None:
    tag = Expected(name="domovoi-vid", owner="plugin:vid", role="plugin", label="the video server",
                   state=RUNNING, image_ref="jellyfin/jellyfin:latest")
    assert image_matches(tag, obs(name="domovoi-vid", config_image="jellyfin/jellyfin"), DockerView(ok=True))
    assert not image_matches(tag, obs(name="domovoi-vid", config_image="evil/jellyfin:latest"),
                             DockerView(ok=True))


def test_t1_the_music_player_tag_replaced() -> None:
    exp = expected(mpd_prefix="domovoi-mpd-", mpd_tag_ref="domovoi-mpd:latest", mpd_image_id=MPD_ID)
    det = run(exp, view(tag_ids={"domovoi-mpd:latest": D_OTHER}))
    (f,) = det.findings
    assert (f.kind, f.key) == ("image", f"tamper:mpd-image:{D_OTHER}")
    assert run(exp, view(tag_ids={"domovoi-mpd:latest": MPD_ID})).findings == []
    # A missing tag (removed to force a rebuild) is not tampering.
    assert run(exp, view(tag_ids={"domovoi-mpd:latest": None})).findings == []
    exp.mpd_tag_hold = "being built"
    assert run(exp, view(tag_ids={"domovoi-mpd:latest": D_OTHER})).findings == []


# ─── T3 config ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("kw", "aspect"),
    [
        ({"privileged": True}, "privileged"),
        ({"network_mode": "host"}, "host_network"),
        ({"pid_mode": "host"}, "host_pid"),
        ({"mounts": (("/var/run/docker.sock", "/var/run/docker.sock"),)}, "docker_socket"),
        ({"mounts": (("\\\\.\\pipe\\docker_engine", "/sock"),)}, "docker_socket"),
        ({"mounts": (("/", "/host"),)}, "root_mount"),
        ({"mounts": (("C:\\", "/host"),)}, "root_mount"),
    ],
)
def test_t3_security_settings_domovoi_never_gives(kw, aspect) -> None:
    det = run(expected(pg()), view(obs(**kw)))
    (f,) = det.findings
    assert (f.cls, f.kind) == (TAMPER, "config") and f.found["settings"] == [aspect]


def test_t3_a_declared_allowance_is_respected() -> None:
    det = run(expected(pg(allow=frozenset({"host_network"}))), view(obs(network_mode="host")))
    assert det.findings == []


def test_t3_applies_to_known_containers_too() -> None:
    det = run(expected(pg(state=KNOWN)), view(obs(privileged=True)))
    assert kinds(det) == [(TAMPER, "config", "domovoi-postgres")]


def test_t3_ordinary_mounts_are_fine() -> None:
    det = run(expected(pg()), view(obs(mounts=(("/home/u/Music", "/music"), ("vol", "/var/lib/mpd")))))
    assert det.findings == []


# ─── T2 unknown ───────────────────────────────────────────────────────────

def _compose_set(**kw) -> ExpectedSet:
    return expected(pg(), compose_project="domovoi",
                    compose_services=frozenset({"postgres", "flyway", "flyway-test", "searxng", "letta"}),
                    mpd_prefix="domovoi-mpd-", mpd_tag_ref="domovoi-mpd:latest", mpd_image_id=MPD_ID, **kw)


def test_t2_an_unknown_compose_service_running() -> None:
    stranger = obs(name="domovoi-helper", id="e" * 64, config_image="evil/helper:1", image_id=D_OTHER,
                   labels={"p": "domovoi", "s": "helper"})
    det = run(_compose_set(), view(obs(), stranger))
    (f,) = det.findings
    assert (f.cls, f.kind, f.container) == (TAMPER, "unknown", "domovoi-helper")
    assert f.key == f"tamper:unknown:domovoi-helper:{D_OTHER}"


def test_t2_a_stopped_unknown_does_nothing_until_it_starts() -> None:
    stranger = obs(name="domovoi-helper", id="e" * 64, running=False, status="exited",
                   labels={"p": "domovoi", "s": "helper"})
    assert run(_compose_set(), view(obs(), stranger)).findings == []


def test_t2_a_one_off_run_and_a_retired_service_are_domovoi_s() -> None:
    run_ = obs(name="domovoi-flyway-test-run-1a2b", id="f" * 64, labels={"p": "domovoi", "s": "flyway-test"})
    office = obs(name="domovoi-onlyoffice", id="a" * 64, config_image="onlyoffice/documentserver",
                 image_id=D_OTHER, labels={"p": "domovoi", "s": "onlyoffice"})
    det = run(_compose_set(), view(obs(), run_, office))
    assert det.findings == []


def test_t2_an_unclaimed_music_player_running_another_image() -> None:
    stray = obs(name="domovoi-mpd-backdoor", id="b" * 64, config_image="alpine:3", image_id=D_OTHER)
    (f,) = run(_compose_set(), view(obs(), stray)).findings
    assert (f.kind, f.container) == ("unknown", "domovoi-mpd-backdoor")


def test_t2_a_removed_room_s_player_left_running_is_only_unrecognized() -> None:
    leftover = obs(name="domovoi-mpd-oldroom", id="b" * 64, config_image="domovoi-mpd:latest", image_id=MPD_ID)
    det = run(_compose_set(), view(obs(), leftover))
    assert det.findings == [] and det.unrecognized == ["domovoi-mpd-oldroom"]


def test_t2_other_installs_and_lookalikes_are_never_incidents() -> None:
    # A test harness's music players, an old plugin's server, another
    # project entirely: listed as unrecognized (when they look like ours),
    # never inspected, never an incident.
    det = run(_compose_set(), view(
        obs(),
        extra_listed=[
            Listed(id="1", name="domovoi-ft-mpd-kitchen"),
            Listed(id="2", name="domovoi-jellyfin"),
            Listed(id="3", name="scooped-pg-funnel-dev"),
            Listed(id="4", name="otherproject-mpd-kitchen", compose_project="otherproject"),
        ],
    ))
    assert det.findings == []
    assert det.unrecognized == ["domovoi-ft-mpd-kitchen", "domovoi-jellyfin"]


def test_t2_needs_the_compose_stack_to_be_ours() -> None:
    stranger = obs(name="domovoi-helper", id="e" * 64, image_id=D_OTHER, labels={"p": "domovoi", "s": "helper"})
    exp = expected(pg(), compose_project=None)
    det = run(exp, view(obs(), stranger))
    assert det.findings == [] and det.unrecognized == ["domovoi-helper"]


# ─── the CLI's output ─────────────────────────────────────────────────────

def _ps_row(cid, names, project="", service="", state="running") -> str:
    return json.dumps({"id": cid, "names": names, "project": project, "service": service, "state": state})


def test_parse_ps_reads_names_and_compose_labels() -> None:
    out = "\n".join([
        _ps_row("a" * 64, "domovoi-postgres", "domovoi", "postgres"),
        _ps_row("d" * 64, "/x,y", state="exited"),
        "", "",
    ])
    listed = parse_ps(out)
    assert listed["domovoi-postgres"].compose_service == "postgres"
    assert listed["domovoi-postgres"].id == "a" * 64
    assert listed["x"].state == "exited"


def test_ps_format_writes_every_field_as_json() -> None:
    # R7-RUNTIME-1: the compose labels are the image author's text; each
    # field goes through Docker's own json encoding, never raw.
    from domovoi.container_guard.docker_cli import _PS_FORMAT

    assert "\t" not in _PS_FORMAT
    assert _PS_FORMAT.count("{{json ") == 6
    assert '{{json (.Label "com.docker.compose.project")}}' in _PS_FORMAT
    assert '{{json (.Label "com.docker.compose.service")}}' in _PS_FORMAT
    # The house label (domovoi/docker_names.py) is written the same way.
    assert '{{json (.Label "org.domovoi.house")}}' in _PS_FORMAT


@pytest.mark.parametrize("sep", ["\n", "\r", "\x0c", "\x0b", "\x1c", "\x85", " ", " ", "\t"])
def test_a_label_with_a_line_break_cannot_forge_a_row(sep) -> None:
    # The forgery a raw label used to allow: a fake row for the database
    # with a made-up id, and an "id" that is a docker option.
    forged = f"x{sep}{'e' * 64}\tdomovoi-postgres\tdomovoi\tpostgres\trunning{sep}--format={{{{json .}}}}\tz"
    out = "\n".join([
        _ps_row("a" * 64, "domovoi-postgres", "domovoi", "postgres"),
        _ps_row("b" * 64, "evil", forged, forged),
    ])
    listed = parse_ps(out)
    assert set(listed) == {"domovoi-postgres", "evil"}
    assert listed["domovoi-postgres"].id == "a" * 64
    assert listed["evil"].compose_project == forged.strip()


@pytest.mark.parametrize("row", [
    {"id": "--format={{json .}}", "names": "domovoi-postgres"},
    {"id": "-s", "names": "domovoi-postgres"},
    {"id": "ABC" * 10, "names": "domovoi-postgres"},
    {"id": "a" * 64, "names": "../bad name"},
    {"id": "a" * 64, "names": 7},
    {"id": 7, "names": "domovoi-postgres"},
    ["a" * 64, "domovoi-postgres"],
])
def test_parse_ps_drops_a_row_that_isn_t_docker_s_shape(row) -> None:
    assert parse_ps(json.dumps(row)) == {}
    assert parse_ps("not json\n") == {}


async def test_inspect_gets_a_double_dash_and_a_non_list_answer_is_no_data(monkeypatch) -> None:
    from domovoi.container_guard.docker_cli import DockerCli

    cli = DockerCli()
    calls = []
    answer = {"inspect": '{"Id": "x"}\n{"Id": "y"}'}

    async def fake_call(args):
        calls.append(args)
        if args[0] == "ps":
            return 0, _ps_row("a" * 64, "domovoi-postgres", "domovoi", "postgres") + "\n", ""
        if args[0] == "inspect":
            return 0, answer["inspect"], ""
        return 0, "", ""

    monkeypatch.setattr(cli, "_call", fake_call)
    monkeypatch.setattr("shutil.which", lambda exe: "docker")
    v = await cli.observe(claim=lambda c: True, image_refs=("domovoi-mpd:latest",))
    assert ["inspect", "--type", "container", "--", "a" * 64] in calls
    # One object per line (a ``--format`` slipped in) is not "no containers".
    assert v.ok is False
    answer["inspect"] = "[]"
    calls.clear()
    v = await cli.observe(claim=lambda c: True, image_refs=("domovoi-mpd:latest",))
    assert v.ok is True
    assert ["image", "inspect", "--format", "{{.Id}}", "--", "domovoi-mpd:latest"] in calls


async def test_the_decoder_prefix_is_inspected_through_a_real_claimer(monkeypatch) -> None:
    # R7-RUNTIME-2: a stray container under the decoder prefix must reach
    # detect with its inspect data, or the T2 rule never fires.
    from domovoi.container_guard.docker_cli import DockerCli
    from domovoi.container_guard.model import DECODER_CONTAINER_PREFIX

    stray = f"{DECODER_CONTAINER_PREFIX}games-7"
    exp = ExpectedSet(mpd_prefix="domovoi-mpd-", compose_project=None)
    claim = Claimer(exp.claimed_names(), compose_project=exp.compose_project, prefixes=exp.prefixes())
    cli = DockerCli()
    inspected: list[list[str]] = []

    async def fake_call(args):
        if args[0] == "ps":
            return 0, _ps_row("f" * 64, stray) + "\n", ""
        if args[0] == "inspect":
            inspected.append(args)
            return 0, json.dumps([{
                "Id": "f" * 64, "Name": "/" + stray, "Image": D_OTHER,
                "State": {"Status": "running", "Running": True},
                "Config": {"Image": "whatever:1"},
            }]), ""
        return 0, "", ""

    monkeypatch.setattr(cli, "_call", fake_call)
    monkeypatch.setattr("shutil.which", lambda exe: "docker")
    v = await cli.observe(claim=claim)
    assert inspected and stray in v.containers
    det = run(exp, v)
    assert [(f.cls, f.container) for f in det.findings] == [(TAMPER, stray)]


def test_parse_inspect_reads_what_the_rules_need() -> None:
    doc = [{
        "Id": "c" * 64, "Name": "/domovoi-postgres", "RestartCount": 2, "Image": D_PG,
        "State": {"Status": "running", "Running": True, "ExitCode": 0, "StartedAt": "2026-10-11T00:00:00Z",
                  "Health": {"Status": "healthy"}},
        "Config": {"Image": "postgres:16", "Labels": {"com.docker.compose.project": "domovoi"}},
        "HostConfig": {"Privileged": False, "NetworkMode": "bridge", "PidMode": ""},
        "Mounts": [{"Type": "volume", "Source": "/var/lib/docker/volumes/x", "Destination": "/data"}],
    }]
    (o,) = parse_inspect(json.dumps(doc))
    assert (o.name, o.running, o.restart_count, o.health, o.image_id) == (
        "domovoi-postgres", True, 2, "healthy", D_PG)
    assert o.security() == []
    assert parse_inspect("not json") == []


def _inspected(host=None, mounts=()) -> Observed:
    doc = [{
        "Id": "c" * 64, "Name": "/domovoi-mpd-x", "Image": D_PG,
        "State": {"Status": "running", "Running": True},
        "Config": {"Image": "domovoi-mpd:latest"},
        "HostConfig": {"NetworkMode": "bridge", "IpcMode": "private", **(host or {})},
        "Mounts": [{"Type": t, "Source": s, "Destination": "/x"} for t, s in mounts],
    }]
    (o,) = parse_inspect(json.dumps(doc))
    return o


@pytest.mark.parametrize("host, mounts, word", [
    ({"CapAdd": ["SYS_ADMIN"]}, (), "added_capabilities"),
    ({"Devices": [{"PathOnHost": "/dev/sda", "PathInContainer": "/dev/sda"}]}, (), "devices"),
    ({"SecurityOpt": ["seccomp=unconfined"]}, (), "unconfined"),
    ({"SecurityOpt": ["apparmor:unconfined"]}, (), "unconfined"),
    ({"SecurityOpt": ["systempaths=unconfined"]}, (), "unconfined"),
    ({"PidMode": "host"}, (), "host_pid"),
    ({"IpcMode": "host"}, (), "host_ipc"),
    ({"UTSMode": "host"}, (), "host_uts"),
    ({"UsernsMode": "host"}, (), "host_userns"),
    ({}, (("bind", "/run"),), "docker_socket"),
    ({}, (("bind", "/var/run"),), "docker_socket"),
    ({}, (("bind", "/run/docker"),), "docker_socket"),
    ({}, (("bind", "/var/run/docker.sock"),), "docker_socket"),
    ({}, (("bind", "/etc"),), "system_mount"),
    ({}, (("bind", "/etc/shadow"),), "system_mount"),
    ({}, (("bind", "/proc"),), "system_mount"),
    ({}, (("bind", "/sys/kernel"),), "system_mount"),
    ({}, (("bind", "/var/lib/docker"),), "system_mount"),
    ({}, (("bind", "//etc/../etc/"),), "system_mount"),
])
def test_t3_reads_every_root_equivalent_setting(host, mounts, word) -> None:
    # MAINREV G4 / R7-RUNTIME-7: T3 used to read five settings only.
    assert word in _inspected(host, mounts).security()


@pytest.mark.parametrize("host, mounts", [
    ({"SecurityOpt": ["no-new-privileges"], "CapDrop": ["ALL"], "IpcMode": "none"}, ()),
    ({"SecurityOpt": ["no-new-privileges:true", "seccomp=/etc/seccomp.json"]}, ()),
    ({"CapAdd": None, "Devices": None, "SecurityOpt": None}, ()),
    # A named volume lives under /var/lib/docker: not a bind of it.
    ({}, (("volume", "/var/lib/docker/volumes/domovoi-pgdata/_data"),)),
    # Docker Desktop shows a Windows folder under /run/desktop/mnt/host.
    ({}, (("bind", "/run/desktop/mnt/host/e/Music"),)),
    ({}, (("bind", "/run/user/1000/thing"),)),
    ({}, (("bind", "/etc/localtime"), ("bind", "/etc/timezone"), ("bind", "/home/alex/Music"))),
    ({}, (("bind", "/etcetera"),)),
    # Jellyfin 1.1.1: --cap-drop ALL, then five of Docker's defaults back.
    ({"CapDrop": ["ALL"], "CapAdd": ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"]}, ()),
    ({"CapAdd": ["CAP_CHOWN", "cap_net_bind_service", " KILL "]}, ()),
])
def test_t3_leaves_ordinary_settings_alone(host, mounts) -> None:
    assert _inspected(host, mounts).security() == []


@pytest.mark.parametrize("caps", [["SYS_ADMIN"], ["CHOWN", "CAP_SYS_PTRACE"], ["ALL"], ["NET_ADMIN"]])
def test_t3_flags_a_capability_outside_docker_s_defaults(caps) -> None:
    assert _inspected({"CapAdd": caps}).security() == ["added_capabilities"]


def _plugin_ctr(**kw) -> Expected:
    base = dict(name="domovoi-vidsrv", owner="plugin:vidsrv", role="plugin", label="the video server",
                state=RUNNING, image_ref=f"vid/server:1@{D_PG}", image_digests=frozenset({D_PG}))
    base.update(kw)
    return Expected(**base)


def test_t3_newer_settings_are_amber_and_name_the_allow_word() -> None:
    # Review of round 7: a running plugin given /dev/dri must not freeze its
    # house at the upgrade; this release it is an amber failure.
    o = obs("domovoi-vidsrv", devices=("/dev/dri",), cap_add=("SYS_ADMIN",))
    det = run(expected(_plugin_ctr()), view(o))
    (f,) = det.findings
    assert (f.cls, f.kind, f.severity, f.container) == (FAILURE, "config", "warn", "domovoi-vidsrv")
    assert f.key.startswith("failure:config:domovoi-vidsrv:")
    assert 'allow = ["added_capabilities", "devices"]' in f.summary
    assert "vidsrv plugin" in f.summary and "nothing is paused" in f.summary
    # Allowed: nothing at all.
    allowed = _plugin_ctr(allow=frozenset({"devices", "added_capabilities"}))
    assert run(expected(allowed), view(o)).findings == []


def test_t3_the_settings_it_read_before_still_freeze() -> None:
    o = obs("domovoi-vidsrv", privileged=True, devices=("/dev/dri",),
            mounts=(("/var/run/docker.sock", "/var/run/docker.sock"),), binds=("/var/run",))
    det = run(expected(_plugin_ctr()), view(o))
    by_cls = {f.cls: f for f in det.findings}
    assert set(by_cls) == {TAMPER, FAILURE}
    assert by_cls[TAMPER].found["settings"] == ["docker_socket", "privileged"]
    # docker_socket froze already (the socket itself): not repeated amber.
    assert by_cls[FAILURE].found["settings"] == ["devices"]


def test_t3_a_socket_folder_alone_is_amber_this_release() -> None:
    o = obs("domovoi-vidsrv", binds=("/run",))
    (f,) = run(expected(_plugin_ctr()), view(o)).findings
    assert (f.cls, f.found["settings"]) == (FAILURE, ["docker_socket"])


def test_t3_new_words_are_allowances_with_plain_words() -> None:
    from domovoi.container_guard.detect import _SECURITY_WORDS
    from domovoi.container_guard.model import ALLOWANCES

    assert set(_SECURITY_WORDS) == ALLOWANCES


def test_the_claimer_inspects_only_what_is_domovoi_s() -> None:
    claim = Claimer({"domovoi-postgres"}, compose_project="domovoi", prefixes=("domovoi-mpd-",))
    assert claim(Listed(id="1", name="domovoi-postgres"))
    assert claim(Listed(id="2", name="anything", compose_project="domovoi"))
    assert claim(Listed(id="3", name="domovoi-mpd-k"))
    assert not claim(Listed(id="4", name="scooped-pg-funnel-dev"))
    assert not claim(Listed(id="5", name="domovoi-ft-mpd-k"))
