"""The containers the core launches itself, against the container guard
(1.6.0; Testing r17 on testvm: about a minute after fast transfer was
turned on, the guard opened an error incident on every house, "The
fast-transfer helper is running with settings Domovoi never gives it (the
host's network)", and froze plugin installs, updates and room upgrades).

The helper is given the host's network on purpose (TRANSPORT 1.3). So the
expectation now matches exactly what the core launches, and anything else
still alarms. These tests take the REAL ``docker run`` arguments
(direct_runtime.run_args, photo_decoder.run_args), turn them into what
``docker inspect`` reports for such a container (the same JSON shape
docker_cli.parse_inspect reads), and run that through the guard's own
comparison.
"""

from __future__ import annotations

import json

import pytest

from domovoi.container_guard.detect import _config_findings
from domovoi.container_guard.docker_cli import parse_inspect
from domovoi.container_guard.expected import direct_expectation, photos_decoder_expectations
from domovoi.container_guard.model import memory_bytes
from domovoi.friend_houses import direct_runtime as drt
from domovoi.friend_houses import photo_decoder


def inspect_doc(args: list[str]) -> dict:
    """What `docker inspect` says about a container `docker run <args>`
    made: the flags the guard reads, mapped as Docker maps them."""
    assert args[0] == "run"
    host: dict = {"NetworkMode": "default", "CapDrop": None, "SecurityOpt": None, "ReadonlyRootfs": False,
                  "Memory": 0, "Privileged": False}
    config: dict = {"User": "", "Labels": {}}
    mounts: list = []
    name = ""
    i = 1
    while i < len(args):
        a = args[i]
        val = args[i + 1] if i + 1 < len(args) else ""
        if a == "--network":
            host["NetworkMode"] = val
        elif a == "--read-only":
            host["ReadonlyRootfs"] = True
            i += 1
            continue
        elif a == "--cap-drop":
            host["CapDrop"] = (host["CapDrop"] or []) + [val]
        elif a == "--security-opt":
            host["SecurityOpt"] = (host["SecurityOpt"] or []) + [val]
        elif a == "--memory":
            host["Memory"] = memory_bytes(val)
        elif a == "--user":
            config["User"] = val
        elif a == "--name":
            name = val
        elif a in ("-v", "--volume"):
            parts = val.split(":")
            ro = parts[-1] == "ro"
            dest = parts[-2] if ro else parts[-1]
            mounts.append({"Type": "bind", "Source": ":".join(parts[:-2] if ro else parts[:-1]),
                           "Destination": dest, "RW": not ro})
        elif a in ("-i", "--rm"):
            i += 1
            continue
        elif not a.startswith("-"):
            break  # the image, then the program's own arguments
        i += 2
    return {"Id": "c" * 64, "Name": "/" + name, "State": {"Status": "running", "Running": True},
            "Config": {**config, "Image": "sha256:" + "a" * 64}, "Image": "sha256:" + "a" * 64,
            "HostConfig": host, "Mounts": mounts}


def _observe(args: list[str]):
    (obs,) = parse_inspect(json.dumps([inspect_doc(args)]))
    return obs


def _helper_args(tmp_path) -> list[str]:
    return drt.run_args(image_id="sha256:" + "a" * 64, outbox=tmp_path / "out", inbox=tmp_path / "in",
                        port=6372)


def test_the_helper_as_the_core_launches_it_raises_nothing(tmp_path) -> None:
    e = direct_expectation(image_id="sha256:" + "a" * 64)
    assert _config_findings(e, _observe(_helper_args(tmp_path))) == []


@pytest.mark.parametrize("change", [
    ("drop", "--read-only"),
    ("swap", "--network", "bridge"),
    ("swap", "--memory", "2g"),
    ("swap", "--user", "0:0"),
    ("swap", "--user", "root"),
    ("swap", "--user", "1000:1000"),
    ("swap", "--user", "65534:0"),
    ("drop_pair", "--cap-drop"),
    ("drop_pair", "--security-opt"),
    ("add_mount", "/:/host"),
    ("rw_outbox",),
])
def test_any_other_helper_shape_still_alarms(tmp_path, change) -> None:
    args = _helper_args(tmp_path)
    kind = change[0]
    if kind == "drop":
        args.remove(change[1])
    elif kind == "swap":
        args[args.index(change[1]) + 1] = change[2]
    elif kind == "drop_pair":
        j = args.index(change[1])
        del args[j:j + 2]
    elif kind == "add_mount":
        j = args.index("-v")
        args[j:j] = ["-v", change[1]]
    elif kind == "rw_outbox":
        j = next(k for k, a in enumerate(args) if a.endswith(f"{drt.OUTBOX_MOUNT}:ro"))
        args[j] = args[j][: -len(":ro")]
    e = direct_expectation(image_id="sha256:" + "a" * 64)
    found = _config_findings(e, _observe(args))
    assert found and all(f.cls == "tamper" for f in found)


def test_the_helper_and_the_decoder_never_run_as_root_whatever_user_the_core_is(tmp_path, monkeypatch) -> None:
    """Testing r19: the harness core runs as root, the helper was launched
    with the core's own uid (--user 0:0), and the guard froze the house
    ("the root user"). Both containers now run as one fixed non-root user,
    and the guard expects exactly that user."""
    import os

    from domovoi.container_guard.model import CORE_LAUNCHED_USER

    assert CORE_LAUNCHED_USER == "65534:65534"
    monkeypatch.setattr(os, "getuid", lambda: 0, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 0, raising=False)
    helper = _helper_args(tmp_path)
    decoder = photo_decoder.run_args("sha256:" + "b" * 64, photo_decoder.slot_name(0))
    for args in (helper, decoder):
        assert args[args.index("--user") + 1] == CORE_LAUNCHED_USER
        assert args.count("--user") == 1
    assert _config_findings(direct_expectation(image_id="sha256:" + "a" * 64), _observe(helper)) == []
    (e, _e1) = photos_decoder_expectations(image_id="sha256:" + "b" * 64)
    assert _config_findings(e, _observe(decoder)) == []
    for bad in ("0:0", "1000:1000"):
        d = list(decoder)
        d[d.index("--user") + 1] = bad
        found = _config_findings(e, _observe(d))
        assert found and all(f.cls == "tamper" for f in found)


def test_privileged_helper_still_freezes_even_with_the_host_network_allowed(tmp_path) -> None:
    doc = inspect_doc(_helper_args(tmp_path))
    doc["HostConfig"]["Privileged"] = True
    (obs,) = parse_inspect(json.dumps([doc]))
    found = _config_findings(direct_expectation(image_id=None), obs)
    assert any("privileged" in f.found.get("settings", []) for f in found)


def test_the_photos_decoder_as_the_core_launches_it_raises_nothing_and_a_change_alarms() -> None:
    args = photo_decoder.run_args("sha256:" + "b" * 64, photo_decoder.slot_name(0))
    (e, _e1) = photos_decoder_expectations(image_id="sha256:" + "b" * 64)
    assert _config_findings(e, _observe(args)) == []
    args[args.index("--network") + 1] = "bridge"
    assert _config_findings(e, _observe(args))
    args2 = photo_decoder.run_args("sha256:" + "b" * 64, photo_decoder.slot_name(0))
    j = args2.index("--log-driver")
    args2[j:j] = ["-v", "/srv/x:/data"]
    assert _config_findings(e, _observe(args2))
