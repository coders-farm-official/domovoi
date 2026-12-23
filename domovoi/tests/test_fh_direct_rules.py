"""Fast transfer's rules (direct.py) and the pure parts of the running side
(direct_service.py, direct_runtime.py) and the lockfile check: settings
and the owner's defaults, the gates in order, the rate and daily limits,
the attempt state machine, the step order, candidates from a NAT report,
STATUS without addresses, log redaction, the container's arguments.
No database, no network."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from domovoi.friend_houses import direct as dr
from domovoi.friend_houses import direct_runtime as drt
from domovoi.friend_houses import direct_service as ds
from domovoi.friend_houses import direct_wire as dw

REPO = Path(__file__).resolve().parents[2]
ON = replace(dr.Settings(), enabled=True, cap_accepted_at=1.0)


# ─── settings ─────────────────────────────────────────────────────────────


def test_the_owners_defaults() -> None:
    s = dr.Settings()
    assert s.enabled is False and s.cap_accepted_at is None
    assert s.port == 6372 and s.upnp and s.punch and not s.forward
    assert s.no_outside_lookups is False                     # outside lookups ON by default
    assert s.limit("friend_in_day_gb") == 20 and s.limit("house_in_day_gb") == 50
    assert s.stun_list == dr.BUILTIN_STUN
    # only the confirmed servers ship on; no big-company server
    assert {h for h, _ in dr.BUILTIN_STUN} == {"stun.nextcloud.com", "stun.freeswitch.org"}
    for h, _ in dr.BUILTIN_STUN:
        assert not any(big in h for big in ("google", "cloudflare", "twilio", "microsoft", "jitsi"))


def test_turning_on_needs_the_data_use_accept() -> None:
    with pytest.raises(dr.DirectError, match="data-use"):
        dr.apply_patch(dr.Settings(), {"enabled": True}, by="admin")
    s = dr.apply_patch(dr.Settings(), {"accept_data_use": True, "enabled": True}, by="admin", now=5.0)
    assert s.enabled and s.cap_accepted_at == 5.0
    # taking the accept back turns it off
    assert dr.apply_patch(s, {"accept_data_use": False}, by="admin").enabled is False
    # stored "on" without the accept never reads as on
    assert dr.from_stored({"enabled": True}).enabled is False
    assert dr.from_stored(dr.to_stored(s)).enabled is True


@pytest.mark.parametrize("patch", [
    {"port": 80}, {"port": 6370}, {"port": "x"}, {"upnp": "yes"},
    {"stun": ["192.0.2.1:3478"]}, {"stun": ["not a host"]}, {"stun": ["stun.example.org:0"]},
    {"stun": ["stun.example.org"] * 2}, {"stun": [f"s{i}.example.org" for i in range(9)]},
    {"limits": {"friend_in_day_gb": 0}}, {"limits": {"nonsense": 1}}, {"limits": {"share_items": 501}},
    {"monthly_cap_gb": -1}, {"enabled": "on"},
])
def test_bad_settings_are_refused_in_plain_words(patch) -> None:
    with pytest.raises(dr.DirectError):
        dr.apply_patch(ON, patch, by="admin")


def test_settings_changes_and_the_stun_list() -> None:
    s = dr.apply_patch(ON, {"port": 7000, "forward": True, "no_outside_lookups": True,
                            "stun": [{"host": "STUN.Example.org", "port": 3478}, "stun.example.net:5349"],
                            "limits": {"friend_in_day_gb": 5, "mbit": 50}}, by="admin")
    assert s.port == 7000 and s.forward and s.no_outside_lookups
    assert s.stun_list == (("stun.example.org", 3478), ("stun.example.net", 5349))
    assert s.limit("friend_in_day_gb") == 5 and s.limit("mbit") == 50
    back = dr.from_stored(dr.to_stored(s))
    assert back == s
    assert dr.apply_patch(s, {"stun": None}, by="admin").stun_list == dr.BUILTIN_STUN


def test_unreadable_stored_values_fall_back_to_defaults() -> None:
    s = dr.from_stored({"port": 99999, "upnp": "x", "limits": {"friend_in_day_gb": -4}, "stun": "nope"})
    assert s.port == 6372 and s.upnp is True and s.limit("friend_in_day_gb") == 20 and s.stun is None
    assert dr.from_stored(None) == dr.Settings()


# ─── gates ────────────────────────────────────────────────────────────────


def _gate(**kw):
    args = dict(policy="always", mac=False, house=ON, friend_enabled=True, consent=True, helper_up=True)
    args.update(kw)
    return dr.local_gate(**args)


def test_local_gates_in_order() -> None:
    assert _gate() is None
    assert _gate(policy="never", mac=True, house=dr.Settings()) is dw.Reason.INTERNET_OFF
    assert _gate(mac=True, house=dr.Settings()) is dw.Reason.NOT_AVAILABLE
    assert _gate(house=dr.Settings(), friend_enabled=False) is dw.Reason.OFF_HERE
    assert _gate(house=replace(ON, cap_accepted_at=None)) is dw.Reason.CAP_NOT_ACCEPTED
    assert _gate(friend_enabled=False, consent=False) is dw.Reason.OFF_FOR_FRIEND
    assert _gate(consent=False, helper_up=False) is dw.Reason.NO_CONSENT
    assert _gate(helper_up=False) is dw.Reason.HELPER_DOWN


def test_peer_gates_before_any_address_is_sent() -> None:
    st = lambda flags: dw.Status(flags, dw.Router.NONE, dw.Nat.UNKNOWN, 1)  # noqa: E731
    full = dw.F_ON_FOR_FRIEND | dw.F_CONSENT | dw.F_HELPER_UP
    assert dr.peer_gate(3, st(full)) is None
    assert dr.peer_gate(2, st(full)) is dw.Reason.VERSION
    assert dr.peer_gate(None, None) is dw.Reason.VERSION
    assert dr.peer_gate(3, None) is dw.Reason.OFF_FOR_FRIEND
    assert dr.peer_gate(3, st(full & ~dw.F_CONSENT)) is dw.Reason.NO_CONSENT
    assert dr.peer_gate(3, st(full & ~dw.F_ON_FOR_FRIEND)) is dw.Reason.OFF_FOR_FRIEND
    assert dr.peer_gate(3, st(full | dw.F_NOT_AVAILABLE)) is dw.Reason.NOT_AVAILABLE
    assert dr.peer_gate(3, st(full & ~dw.F_HELPER_UP)) is dw.Reason.HELPER_DOWN


# ─── limits ───────────────────────────────────────────────────────────────


def test_rates_one_live_per_friend_four_per_house_thirty_an_hour() -> None:
    t = [0.0]
    r = dr.Rates(lambda: t[0])
    assert r.start("a", b"1") is None
    assert r.start("a", b"2") is dw.Reason.BUSY
    for f in "bcd":
        assert r.start(f, f.encode()) is None
    assert r.start("e", b"e") is dw.Reason.BUSY            # four at once for the house
    for f in "abcd":
        r.end(f, f.encode() if f != "a" else b"1")
    for i in range(dr.OFFERS_PER_HOUR - 1):
        assert r.start("a", bytes([i])) is None
        r.end("a", bytes([i]))
    reason, retry = r.check("a")
    assert reason is dw.Reason.RATE and 2 <= retry <= 3601
    t[0] += 3601
    assert r.check("a") == (None, 0)
    r.end("zz", b"x")                                       # ending an unknown one is harmless


def test_daily_limits() -> None:
    gb = dr.GB
    assert dr.daily_reason(size=gb, friend_in_today=19 * gb, house_in_today=0, house=ON) is None
    assert dr.daily_reason(size=gb + 1, friend_in_today=19 * gb, house_in_today=0, house=ON) is dw.Reason.DAILY_LIMIT
    assert dr.daily_reason(size=gb, friend_in_today=0, house_in_today=50 * gb, house=ON) is dw.Reason.DAILY_LIMIT
    assert dr.daily_out_reason(size=1, house_out_today=50 * gb, house=ON) is dw.Reason.DAILY_LIMIT
    # R8M-FRIEND-4: one friend uses at most half the day's sending allowance.
    assert dr.daily_out_reason(size=gb, house_out_today=0, house=ON, friend_out_today=24 * gb) is None
    assert dr.daily_out_reason(size=gb + 1, house_out_today=0, house=ON, friend_out_today=24 * gb) \
        is dw.Reason.DAILY_LIMIT
    custom = dr.apply_patch(ON, {"limits": {"friend_in_day_gb": 100, "house_in_day_gb": 200}}, by="admin")
    assert dr.daily_reason(size=gb, friend_in_today=50 * gb, house_in_today=50 * gb, house=custom) is None
    assert dr.share_reason(size=101 * gb, items=1, largest=1, house=ON) is dw.Reason.TOO_BIG
    assert dr.share_reason(size=1, items=501, largest=1, house=ON) is dw.Reason.TOO_BIG
    assert dr.share_reason(size=1, items=1, largest=51 * gb, house=ON) is dw.Reason.TOO_BIG
    assert dr.share_reason(size=gb, items=10, largest=gb, house=ON) is None


# ─── the state machine ────────────────────────────────────────────────────


def test_initiator_happy_path_and_a_failed_step() -> None:
    a = dr.Attempt(b"\x01" * 16, "f", initiator=True, purpose=dw.Purpose.TEST)
    for ev, phase in (("send_offer", dr.Phase.OFFERED), ("recv_answer_ok", dr.Phase.ANSWERED),
                      ("send_go", dr.Phase.STEPPING), ("step_failed", dr.Phase.ANSWERED),
                      ("send_go", dr.Phase.STEPPING), ("step_ok", dr.Phase.CONNECTED),
                      ("finish", dr.Phase.DONE)):
        assert a.move(ev) is phase
    assert a.done
    with pytest.raises(dr.BadTransition):
        a.move("cancel")                                    # nothing after the end


def test_responder_path_and_frames_out_of_order() -> None:
    a = dr.Attempt(b"\x02" * 16, "f", initiator=False, purpose=dw.Purpose.TEST)
    with pytest.raises(dr.BadTransition):
        a.move("recv_go")                                   # GO before this side answered
    a.move("send_answer_ok")
    with pytest.raises(dr.BadTransition):
        a.move("send_offer")                                # a responder never offers
    a.move("recv_go")
    with pytest.raises(dr.BadTransition):
        a.move("recv_go")                                   # a second GO while one runs
    a.move("step_failed")
    a.move("cancel")
    assert a.phase is dr.Phase.CANCELLED


def test_at_most_three_steps() -> None:
    a = dr.Attempt(b"\x03" * 16, "f", initiator=True, purpose=dw.Purpose.TEST)
    a.move("send_offer")
    a.move("recv_answer_ok")
    for _ in range(dr.MAX_STEPS):
        a.move("send_go")
        a.move("step_failed")
        a.steps.append(("punch", "no_packets"))
    with pytest.raises(dr.BadTransition):
        a.move("send_go")


def test_a_refusal_ends_the_initiator() -> None:
    a = dr.Attempt(b"\x04" * 16, "f", initiator=True, purpose=dw.Purpose.TEST)
    a.move("send_offer")
    a.move("recv_answer_no")
    a.fail(dw.Reason.DECLINED)
    assert a.phase is dr.Phase.FAILED and a.reason is dw.Reason.DECLINED


def test_the_owners_step_order() -> None:
    assert dr.step_order(mine={"lan", "upnp"}, theirs={"stun"}, punch_here=True, punch_there=True) == \
        ["dial_back", "punch"]
    assert dr.step_order(mine={"stun"}, theirs={"forward"}, punch_here=True, punch_there=True) == ["dial", "punch"]
    assert dr.step_order(mine={"upnp"}, theirs={"upnp"}, punch_here=False, punch_there=True) == \
        ["dial_back", "dial"]
    assert dr.step_order(mine={"lan"}, theirs={"lan"}, punch_here=False, punch_there=False) == ["dial"]
    assert dr.step_order(mine={"stun"}, theirs={"stun"}, punch_here=True, punch_there=True) == ["punch"]


def test_connected_and_network_sentences() -> None:
    assert dr.connected_sentence("punch", "stun", friend="The Smiths").startswith("Connected directly.")
    assert "don't need one" in dr.connected_sentence("punch", "stun", friend="x")
    assert dr.connected_sentence("dial", "upnp", friend="The Smiths") == "Connected through The Smiths's router."
    assert dr.connected_sentence("dial", "lan", friend="x") == "Connected over your home network."
    assert "port forward on your router won't help" in dr.nat_sentence(
        nat="keeps_port", carrier_nat=True, two_routers=False, lookups_off=False)
    assert "bridge mode" in dr.nat_sentence(nat="unknown", carrier_nat=False, two_routers=True, lookups_off=False)
    assert "guess" in dr.nat_sentence(nat="unknown", carrier_nat=False, two_routers=False, lookups_off=True)
    assert dr.nat_sentence(nat="keeps_port", carrier_nat=False, two_routers=False, lookups_off=False) is None


# ─── logging ──────────────────────────────────────────────────────────────


def test_log_lines_never_carry_addresses_keys_or_tokens(caplog) -> None:
    caplog.set_level(logging.INFO, logger="domovoi.friend_houses.direct")
    secret = "ab" * 32
    dr.log.info("dialled %s:%d and %s with %s", "203.0.113.7", 6372, "2001:db8::5", secret)
    dr.log.info("fe80::1 and ::ffff:198.51.100.2 and 192.168.1.20")
    text = caplog.text
    for leak in ("203.0.113.7", "2001:db8", secret, "fe80::1", "198.51", "ffff", "192.168.1.20"):
        assert leak not in text, leak
    assert "[address]" in text and "[hex]" in text
    # the redaction keeps the words
    assert dr.redact("a friend's attempt ended: failed (no_packets)") == "a friend's attempt ended: failed (no_packets)"


def test_the_service_logs_through_the_redacting_logger() -> None:
    assert ds.log is dr.log
    assert any(isinstance(f, dr.Redact) for f in dr.log.filters)


# ─── candidates and STATUS ────────────────────────────────────────────────


REPORT = {
    "lan": ["192.168.1.20", "127.0.0.1"], "ipv6": ["2001:db8::20", "fe80::1"],
    "router": "upnp", "mapping_ok": True, "external": "203.0.113.7", "external_port": 6372,
    "mapped": {"address": "203.0.113.7", "port": 41000}, "nat": "one_mapping",
}


def test_candidates_from_a_report_are_checked_and_ordered() -> None:
    got = [(dw.Kind(c.kind).name.lower(), c.address, c.port) for c in ds.candidates(REPORT, ON)]
    assert got == [("lan", "192.168.1.20", 6372), ("ipv6", "2001:db8::20", 6372),
                   ("upnp", "203.0.113.7", 6372), ("stun", "203.0.113.7", 41000)]
    # the guess is dropped as a duplicate of the mapping; loopback and link-local never appear
    off = replace(ON, no_outside_lookups=True, forward=True)
    kinds = [dw.Kind(c.kind).name.lower() for c in ds.candidates(dict(REPORT, mapping_ok=False), off)]
    assert "stun" not in kinds and "forward" in kinds
    assert len(ds.candidates({"lan": [f"10.0.0.{i}" for i in range(1, 40)]}, ON)) == dw.MAX_CANDIDATES


def test_status_flags_follow_the_switches_and_never_an_address(monkeypatch) -> None:
    monkeypatch.setitem(ds._STATE, "last_probe", {"router": "upnp", "mapping_ok": True, "nat": "keeps_port",
                                                  "carrier_nat": False, "two_routers": False, "ipv6": True})
    monkeypatch.setattr(ds, "helper", lambda: object())
    monkeypatch.setattr(ds, "is_mac", lambda: False)
    f = ds.FriendInfo("f", "The Smiths", b"h" * 32, b"s" * 32, b"o" * 32, 3, False, enabled=True, consent=True)
    st = ds.my_status(ON, f)
    for flag in (dw.F_ON_FOR_FRIEND, dw.F_CONSENT, dw.F_IPV6, dw.F_LOOKUPS, dw.F_MAPPING_WORKS, dw.F_HELPER_UP):
        assert st.has(flag)
    assert st.router is dw.Router.UPNP and st.nat is dw.Nat.KEEPS_PORT
    off = ds.my_status(replace(ON, no_outside_lookups=True), replace(f, consent=False, enabled=False))
    assert not off.has(dw.F_ON_FOR_FRIEND) and not off.has(dw.F_CONSENT) and not off.has(dw.F_LOOKUPS)
    monkeypatch.setattr(ds, "is_mac", lambda: True)
    mac = ds.my_status(ON, f)
    assert mac.has(dw.F_NOT_AVAILABLE) and not mac.has(dw.F_ON_FOR_FRIEND)
    # the helper's "udp_blocked" (two outside servers asked, no answer) reaches the friend as such
    monkeypatch.setitem(ds._STATE, "last_probe", {"nat": "udp_blocked"})
    assert ds.my_status(ON, f).nat is dw.Nat.UDP_BLOCKED


def test_the_stun_pick_respects_the_switch() -> None:
    assert ds._pick_stun(replace(ON, no_outside_lookups=True)) == []
    picked = ds._pick_stun(ON)
    assert len(picked) == 2 and {p["name"] for p in picked} <= {h for h, _ in dr.BUILTIN_STUN}


def test_an_event_that_fails_its_second_check_is_dropped(monkeypatch) -> None:
    spawned = []
    monkeypatch.setattr(ds, "_spawn", lambda coro, name: (spawned.append(name), coro.close()))
    ds.on_event({"event": "direct", "house": "ab" * 32, "body": "00" * 30})
    ds.on_event({"event": "direct", "house": "zz", "body": ""})
    assert spawned == []
    body = dw.cancel(b"\x05" * 16, dw.Cancel(dw.Reason.CANCELLED, 0))
    ds.on_event({"event": "direct", "house": "ab" * 32, "body": body.hex()})
    ds.on_event({"event": "direct_unknown", "house": "ab" * 32, "attempt": ("05" * 16)})
    ds.on_event({"event": "direct_unknown", "house": "ab" * 32, "attempt": "00" * 16})  # no attempt: nothing
    assert spawned == ["fh-direct-frame", "fh-direct-version"]


# ─── the container and the lockfile ───────────────────────────────────────


def test_the_helper_container_is_hardened() -> None:
    args = drt.run_args(image_id="sha256:abc", outbox=PurePosixPath("/srv/out"), inbox=PurePosixPath("/srv/in"),
                        port=6372)
    joined = " ".join(args)
    for want in ("--network host", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
                 "--memory 256m", "--memory-swap 256m", "--pids-limit 64", "--log-driver none",
                 "--user 65534:65534", "-v /srv/out:/var/lib/fh-direct/out:ro", "-v /srv/in:/var/lib/fh-direct/in"):
        assert want in joined, want
    assert "--privileged" not in joined and "docker.sock" not in joined and "seccomp=unconfined" not in joined
    assert "--cap-add" not in joined
    assert args[-2:] == ["--port", "6372"]
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
    assert len(mounts) == 2                                   # the two staging folders only
    with pytest.raises(ValueError):
        drt.run_args(image_id="x", outbox=Path("/o"), inbox=Path("/i"), port=80)


def test_the_helper_image_shares_the_pinned_base_and_ships_no_npm() -> None:
    base = lambda p: [x for x in p.read_text(encoding="utf-8").splitlines() if x.startswith("FROM ")]  # noqa: E731
    assert base(drt.DOCKERFILE) == base(REPO / "domovoi" / "Dockerfile.fh-listener")
    text = drt.DOCKERFILE.read_text(encoding="utf-8")
    assert "@sha256:" in base(drt.DOCKERFILE)[0]
    assert "npm" not in text.split("apt-get install", 1)[1].splitlines()[0]
    assert "miniupnpc" in text and "natpmpc" in text
    for rel in drt.SOURCES:
        assert (drt.HELPER_ROOT / rel).is_file(), rel
    # Every module the helper has goes into the image (a missing one fails
    # only inside the container, at the first require).
    shipped = {s for s in drt.SOURCES if s.startswith("src/")}
    assert {f"src/{p.name}" for p in (drt.HELPER_ROOT / "src").glob("*.js")} == shipped


def test_no_vendored_dependencies_means_not_installed(monkeypatch, tmp_path) -> None:
    import hashlib

    from domovoi.friend_houses import direct_vendor as dv

    monkeypatch.setattr(dv, "IN_TREE", tmp_path / "missing.tar")
    monkeypatch.setattr(dv, "CACHE_DIR", tmp_path / "cache")
    assert drt.installed() is False
    with pytest.raises(drt.NotInstalled):
        drt.context_tar()
    tar = tmp_path / "node_modules.tar"
    tar.write_bytes(b"x" * 10)
    monkeypatch.setattr(dv, "IN_TREE", tar)
    pin = tmp_path / "vendor.json"
    pin.write_text(json.dumps({"asset": dv.ASSET, "sha256": hashlib.sha256(b"x" * 10).hexdigest(), "size": 10,
                               "lockfile_sha256": dv.lockfile_sha256()}), encoding="utf-8")
    monkeypatch.setattr(dv, "PIN_PATH", pin)
    import io
    import tarfile

    names = tarfile.open(fileobj=io.BytesIO(drt.context_tar())).getnames()
    assert names[0] == "Dockerfile" and "node_modules.tar" in names
    assert {f"app/{s}" for s in drt.SOURCES} <= set(names)
    assert drt.build_sha() == drt.build_sha()                 # byte-for-byte stable


def _lockcheck():
    import importlib.util

    spec = importlib.util.spec_from_file_location("fh_direct_lockcheck", REPO / "scripts" / "dev" / "fh_direct_lockcheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_committed_lockfile_is_permissive_and_bans_the_dht() -> None:
    mod = _lockcheck()
    lock = json.loads((REPO / "domovoi" / "fh_direct" / "package-lock.json").read_text(encoding="utf-8"))
    assert mod.problems(lock) == []
    names = {p.rsplit("node_modules/", 1)[-1] for p in lock["packages"] if p}
    assert {"udx-native", "@hyperswarm/secret-stream"} <= names
    assert not names & mod.BANNED


def test_the_lockfile_check_catches_each_problem() -> None:
    mod = _lockcheck()
    ok = {"version": "1", "license": "MIT", "resolved": "https://registry.npmjs.org/x/-/x-1.tgz",
          "integrity": "sha512-abc"}
    lock = {"lockfileVersion": 3, "packages": {
        "": {"dependencies": {"udx-native": "^1.22.2"}},
        "node_modules/hyperdht": ok,
        "node_modules/gpl-thing": dict(ok, license="GPL-3.0"),
        "node_modules/a/node_modules/dht-rpc": ok,
        "node_modules/elsewhere": dict(ok, resolved="https://example.org/x.tgz"),
        "node_modules/nohash": dict(ok, integrity="sha1-abc"),
        "node_modules/scripty": dict(ok, hasInstallScript=True),
    }}
    found = "\n".join(mod.problems(lock))
    for want in ("one exact version", "hyperdht: banned", "GPL-3.0", "dht-rpc: banned",
                 "elsewhere: not resolved", "nohash: no sha512", "scripty: has an install script"):
        assert want in found, want


# ─── the page and the public words ────────────────────────────────────────


def test_the_page_card_is_loaded_cached_and_worded_as_decided() -> None:
    static = REPO / "web" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    assert html.index('src="friend_direct.jsx"') < html.index('src="friend_houses.jsx"')
    assert "'/friend_direct.jsx'" in (static / "sw.js").read_text(encoding="utf-8")
    jsx = (static / "friend_direct.jsx").read_text(encoding="utf-8")
    assert "Faster direct connections between friend houses" in jsx
    assert "Not required, only more reliable" in jsx          # the owner's words about step 2
    assert "Don’t ask outside servers" in jsx and "I understand" in jsx and "Test this house" in jsx
    assert "Instructions for a helper" in jsx and "include my addresses" in jsx
    assert "FhDirectCard" in (static / "friend_houses.jsx").read_text(encoding="utf-8")


def test_no_public_text_names_the_library() -> None:
    banned = "hyper" + "swarm"
    public = [REPO / "web" / "static" / "friend_direct.jsx", REPO / "scripts" / "manual" / "manual.md",
              REPO / "docs" / "SECURITY_PRIVACY.md", REPO / "docs" / "API_REFERENCE.md",
              REPO / "docs" / "INTERNET.md", REPO / "docs" / "LICENSES.md", REPO / "docs" / "CONTAINER_GUARD.md",
              REPO / "domovoi" / "friend_houses" / "direct.py", REPO / "domovoi" / "friend_houses" / "direct_wire.py"]
    for p in public:
        assert banned not in p.read_text(encoding="utf-8").lower(), p.name


async def test_a_cleanup_uses_only_an_image_of_this_very_code(monkeypatch) -> None:
    """prepare_existing: an old router mapping is never a reason to build."""
    from types import SimpleNamespace

    from domovoi.friend_houses import direct_runtime as drt

    async def nothing():
        return None

    async def recorded():
        return "sha256:abc"

    have = {"sha": "old"}

    async def info(ref):
        return SimpleNamespace(image_id=ref, build_sha=have["sha"])

    async def never():
        raise AssertionError("built")

    monkeypatch.setattr(drt, "_names_ready", nothing)
    monkeypatch.setattr(drt, "_recorded", recorded)
    monkeypatch.setattr(drt, "image_info", info)
    monkeypatch.setattr(drt, "remove", nothing)
    monkeypatch.setattr(drt, "build_sha", lambda: "new")
    monkeypatch.setattr(drt, "ensure_image", never)
    with pytest.raises(drt.NotInstalled):
        await drt.prepare_existing()
    have["sha"] = "new"
    assert await drt.prepare_existing() == "sha256:abc"
