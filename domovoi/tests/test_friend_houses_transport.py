"""Friend Houses transport pieces: the Tor folder and its rules
(tor_config.py), the SOCKS dialer (connect.py) and the inbound listener
(listener.py). Everything runs over loopback; real Tor is the spike rig's
job, not the suite's."""

from __future__ import annotations

import asyncio
import json
import os
import struct
import time

import pytest

from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import tor_config as tc

# ─── what the daemon should be doing ──────────────────────────────────────


@pytest.mark.parametrize("enabled,policy,friends,invites,run", [
    (False, "always", 3, 1, False),   # off by default: nothing runs
    (True, "never", 3, 1, False),     # "never" stops it, friends or not
    (True, "always", 0, 0, False),    # nothing to do: stopped, not idle
    (True, "always", 1, 0, True),
    (True, "sometimes", 0, 1, True),
])
def test_the_daemon_runs_only_when_it_has_a_job(enabled, policy, friends, invites, run) -> None:
    w = tc.wanted(enabled=enabled, internet_policy=policy, friends=friends, open_invites=invites)
    assert w.run is run
    if not run:
        assert not w.main_onion and not w.pairing_onion


def test_no_friends_means_no_main_onion_in_the_config() -> None:
    only_invites = tc.render_torrc(tc.wanted(enabled=True, internet_policy="always",
                                             friends=0, open_invites=1))
    assert "hs-main" not in only_invites and "hs-pairing" in only_invites
    both = tc.render_torrc(tc.wanted(enabled=True, internet_policy="always",
                                     friends=2, open_invites=1))
    assert "hs-main" in both and "unix:/run/fh/listen/main.sock" in both
    for text in (only_invites, both):
        assert "SocksPort 0" in text     # the serving Tor has none (R8M-STRANGER-2)
        assert "ControlPort" not in text  # no control port, ever
        assert "SocksPort 9050" not in text
    client = tc.render_client_torrc(tc.wanted(enabled=True, internet_policy="always", friends=2, open_invites=1))
    assert "SocksPort unix:/run/fh/socks OnionTrafficOnly ExtendedErrors\n" in client and "HiddenService" not in client
    assert "ControlPort" not in client


def test_an_onion_appearing_is_a_restart_never_a_reload() -> None:
    off = tc.Wanted(False, False, False)
    invites = tc.Wanted(True, False, True)
    friends = tc.Wanted(True, True, True)
    assert tc.plan_change(None, off) == "none"
    assert tc.plan_change(off, invites) == "start"
    assert tc.plan_change(invites, friends) == "restart"  # first friend: S1 finding 1
    assert tc.plan_change(friends, friends) == "reload"   # client list changed
    # The pairing onion is open on purpose: a friend file made, used or
    # withdrawn is a reload, never a restart (Testing r23).
    assert tc.plan_change(friends, tc.Wanted(True, True, False)) == "reload"
    assert tc.plan_change(tc.Wanted(True, True, False), friends) == "reload"
    assert tc.plan_change(friends, invites) == "restart"  # the main onion goes
    assert tc.plan_change(friends, off) == "stop"


def test_the_folder_writes_tors_key_formats(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    reach = tc.ReachKey.generate()
    folder.authorize("f1", reach.public, 0)
    auth = (tmp_path / "data/hs-main/authorized_clients/f1.auth").read_text()
    assert auth == f"descriptor:x25519:{tc.tor_b32(reach.public)}\n"
    assert len(tc.tor_b32(reach.public)) == 52
    assert folder.authorized() == {"f1"}
    onion = bytes(range(32))
    folder.hold_key_for("f1", onion, reach.private)
    line = (tmp_path / "data/clientauth/f1.auth_private").read_text()
    assert line == f"{fid.onion_address(onion)[:-6]}:descriptor:x25519:{tc.tor_b32(reach.private)}\n"
    folder.deauthorize("f1", 0)
    folder.drop_key_for("f1")
    assert folder.authorized() == set()
    with pytest.raises(ValueError):
        folder.authorize("../escape", reach.public, 0)


def test_a_stray_key_file_name_is_ignored(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    (tmp_path / "data/hs-main/authorized_clients/x!.auth").write_text("junk")
    (tmp_path / "data/clientauth/X Y.auth_private").write_text("junk")
    assert folder.authorized() == set() and folder.held() == set()


def test_key_files_are_written_through_a_fresh_temp_name(tmp_path, monkeypatch) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    target = tmp_path / "data/torrc"
    # A file sitting at the old fixed temp name is neither used nor touched.
    victim = tmp_path / "victim"
    victim.write_text("keep")
    fixed = target.with_name(".torrc.tmp")
    fixed.write_text("planted")
    opened: list[tuple[str, int]] = []
    real_open = os.open

    def spy(path, flags, mode=0o777):
        opened.append((str(path), flags))
        return real_open(path, flags, mode)

    monkeypatch.setattr(tc.os, "open", spy)
    folder.write_torrc(tc.Wanted(True, False, True))
    (_client_path, _client_flags), (path, flags) = opened   # the client Tor's torrc first
    assert path != str(fixed) and flags & os.O_EXCL
    assert flags & getattr(os, "O_NOFOLLOW", 0) == getattr(os, "O_NOFOLLOW", 0)
    assert fixed.read_text() == "planted" and victim.read_text() == "keep"
    assert "HiddenServiceDir" in target.read_text()
    assert not [p for p in target.parent.iterdir() if p.name.endswith(".tmp") and p != fixed]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_every_folder_tor_reads_is_private(tmp_path) -> None:
    # Tor refuses to start when an onion folder is group- or world-readable
    # (found by the F1 two-house rig).
    import stat

    os.umask(0o022)
    folder = tc.TorFolder(tmp_path / "fh" / "tor")
    folder.ensure()
    for path in (folder.root, folder.data, folder.data / "hs-main",
                 folder.data / "hs-main" / "authorized_clients", folder.data / "hs-pairing",
                 folder.data / "clientauth", folder.data / "tor", folder.run):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o700, path


def test_the_onion_key_comes_from_tors_hostname_file(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    assert folder.onion_key() is None
    key = bytes(range(32))
    (tmp_path / "data/hs-main/hostname").write_text(fid.onion_address(key) + "\n")
    assert folder.onion_key() == key
    folder.forget_onion("hs-main")
    assert folder.onion_key() is None


# ─── the SOCKS dialer ─────────────────────────────────────────────────────


async def _fake_socks(reply: int, seen: list):
    async def handler(reader, writer):
        assert await reader.readexactly(3) == b"\x05\x01\x00"
        writer.write(b"\x05\x00")
        head = await reader.readexactly(5)
        host = await reader.readexactly(head[4])
        port = struct.unpack(">H", await reader.readexactly(2))[0]
        seen.append((head[:4], host.decode(), port))
        writer.write(bytes([5, reply, 0, 1]) + b"\x00" * 6)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_socks_asks_for_the_onion_on_port_80() -> None:
    seen: list = []
    onion = fid.onion_address(bytes(range(32)))
    server, port = await _fake_socks(0, seen)
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await fc.socks_connect(reader, writer, onion)
        writer.close()
    assert seen == [(b"\x05\x01\x00\x03", onion, 80)]


async def test_socks_refusals_read_as_plain_words() -> None:
    onion = fid.onion_address(bytes(range(32)))
    server, port = await _fake_socks(0xF4, [])
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        with pytest.raises(fc.Unreachable, match="client authorization missing"):
            await fc.socks_connect(reader, writer, onion)
        writer.close()


async def test_socks_with_an_isolation_token_authenticates_with_it() -> None:
    seen: list = []
    onion = fid.onion_address(bytes(range(32)))

    async def handler(reader, writer):
        assert await reader.readexactly(3) == b"\x05\x01\x02"   # username/password only
        writer.write(b"\x05\x02")
        ver, ulen = await reader.readexactly(2)
        user = await reader.readexactly(ulen)
        plen = (await reader.readexactly(1))[0]
        await reader.readexactly(plen)
        seen.append((ver, user.decode(), plen))
        writer.write(b"\x01\x00")
        head = await reader.readexactly(5)
        host = await reader.readexactly(head[4])
        await reader.readexactly(2)
        seen.append(host.decode())
        writer.write(bytes([5, 0, 0, 1]) + b"\x00" * 6)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
        await fc.socks_connect(reader, writer, onion, isolation="abc123")
        writer.close()
    assert seen == [(1, "abc123", 1), onion]


def test_a_failure_moves_that_onion_to_a_new_circuit_and_only_that_one() -> None:
    a = fid.onion_address(bytes(range(32)))
    b = fid.onion_address(bytes(range(1, 33)))
    first_a, first_b = fc.isolation_for(a), fc.isolation_for(b)
    assert fc.isolation_for(a) == first_a            # normal sends reuse the open circuit
    assert first_a != first_b                        # each friend has its own
    fc.fresh_route(a)
    assert fc.isolation_for(a) != first_a            # after a failure: a fresh one
    assert fc.isolation_for(b) == first_b


async def test_socks_refuses_anything_but_an_onion() -> None:
    reader = asyncio.StreamReader()
    with pytest.raises(ValueError):
        await fc.socks_connect(reader, None, "example.com")  # type: ignore[arg-type]


# ─── the listener ─────────────────────────────────────────────────────────


def _house(tmp_path, name):
    keys = fid.create(tmp_path / f"{name}.json")
    hello = fs.Hello(keys.address_statement(bytes(32), 1_800_000_000), b"\x02" * 8)
    return keys, hello


def _write_friends(folder, *keys_list) -> None:
    doc = {k.session_key.hex(): k.house_key.hex() for k in keys_list}
    path = folder / fl.FRIENDS_FILE
    path.write_text(json.dumps(doc), encoding="utf-8")
    # Make sure the change is seen even within one mtime tick.
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))


async def _listener(tmp_path, keys, hello):
    folder = tmp_path / "listener"
    folder.mkdir()
    (folder / fl.HELLO_FILE).write_bytes(hello.to_bytes())
    state = fl.State(folder, keys)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], folder, state


async def _call(port, keys, hello, friend):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    return await fs.initiate(reader, writer, keys=keys, me=hello, friend=friend)


async def test_the_listener_answers_friends_and_reports_im_back(tmp_path, capsys) -> None:
    b_keys, b_hello = _house(tmp_path, "b")
    a_keys, a_hello = _house(tmp_path, "a")
    server, port, folder, _ = await _listener(tmp_path, b_keys, b_hello)
    _write_friends(folder, a_keys)
    async with server:
        sess = await _call(port, a_keys, a_hello, fs.Friend(b_keys.house_key, b_keys.session_key))
        assert await sess.ping() >= 0
        await sess.send(fs.Kind.IM_BACK)
        await sess.close()
        await asyncio.sleep(0.1)
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["event"] for e in events] == ["connected", "im_back"]
    assert events[1]["house"] == a_keys.house_key.hex()


async def test_removing_a_friend_takes_effect_on_the_next_connection(tmp_path) -> None:
    b_keys, b_hello = _house(tmp_path, "b")
    a_keys, a_hello = _house(tmp_path, "a")
    server, port, folder, _ = await _listener(tmp_path, b_keys, b_hello)
    b_view = fs.Friend(b_keys.house_key, b_keys.session_key)
    _write_friends(folder, a_keys)
    async with server:
        sess = await _call(port, a_keys, a_hello, b_view)
        await sess.close()
        _write_friends(folder)  # A removed
        with pytest.raises(fs.SessionRefused):
            await _call(port, a_keys, a_hello, b_view)


async def test_an_unreadable_friend_list_lets_nobody_in(tmp_path) -> None:
    b_keys, b_hello = _house(tmp_path, "b")
    a_keys, a_hello = _house(tmp_path, "a")
    server, port, folder, _ = await _listener(tmp_path, b_keys, b_hello)
    (folder / fl.FRIENDS_FILE).write_text("{not json", encoding="utf-8")
    async with server:
        with pytest.raises(fs.SessionRefused):
            await _call(port, a_keys, a_hello, fs.Friend(b_keys.house_key, b_keys.session_key))


async def test_one_friend_cant_hold_every_slot(tmp_path) -> None:
    b_keys, b_hello = _house(tmp_path, "b")
    a_keys, a_hello = _house(tmp_path, "a")
    server, port, folder, _ = await _listener(tmp_path, b_keys, b_hello)
    _write_friends(folder, a_keys)
    b_view = fs.Friend(b_keys.house_key, b_keys.session_key)
    async with server:
        held = [await _call(port, a_keys, a_hello, b_view) for _ in range(fl.MAX_PER_FRIEND)]
        with pytest.raises(fs.SessionRefused):
            await _call(port, a_keys, a_hello, b_view)
        for sess in held:
            await sess.close()


async def test_silent_callers_cant_hold_every_slot(tmp_path) -> None:
    b_keys, b_hello = _house(tmp_path, "b")
    a_keys, a_hello = _house(tmp_path, "a")
    server, port, folder, state = await _listener(tmp_path, b_keys, b_hello)
    _write_friends(folder, a_keys)
    async with server:
        silent = [await asyncio.open_connection("127.0.0.1", port)
                  for _ in range(fl.MAX_CONNECTIONS)]
        # The oldest silent callers were closed to make room.
        first_reader = silent[0][0]
        assert await asyncio.wait_for(first_reader.read(), 2.0) == b""
        assert len(state._handshaking) <= fl.MAX_HANDSHAKING
        sess = await _call(port, a_keys, a_hello, fs.Friend(b_keys.house_key, b_keys.session_key))
        assert await sess.ping() >= 0
        await sess.close()
        for _, w in silent:
            w.close()


async def test_a_ping_flood_closes_the_connection(tmp_path) -> None:
    b_keys, b_hello = _house(tmp_path, "b")
    a_keys, a_hello = _house(tmp_path, "a")
    server, port, folder, _ = await _listener(tmp_path, b_keys, b_hello)
    _write_friends(folder, a_keys)
    async with server:
        sess = await _call(port, a_keys, a_hello, fs.Friend(b_keys.house_key, b_keys.session_key))
        for _ in range(fl.PINGS_PER_CONNECTION):
            assert await sess.ping() >= 0
        with pytest.raises(fs.SessionRefused):
            await sess.ping(timeout=5)
        await sess.close()


def test_admitting_closes_the_oldest_unfinished_handshake_first() -> None:
    from collections import deque

    class W:
        closed = False

        def close(self):
            self.closed = True

    a, b = W(), W()
    waiting = deque([a, b])
    assert fl._admit(1, 8, waiting, 2) and a.closed and not b.closed  # too many waiting
    assert fl._admit(8, 8, waiting, 4) and b.closed                    # every slot taken
    assert not fl._admit(8, 8, deque(), 4)                             # all past the handshake


# ─── Testing r19 (r18 note): a stuck Tor client is restarted ─────────────


async def test_a_stretch_of_nothing_but_tor_timeouts_restarts_tor_and_an_offline_friend_doesnt(monkeypatch) -> None:
    import time

    from domovoi.friend_houses import service
    from domovoi.friend_houses import tor_runtime as rt

    restarts: list[int] = []

    async def restart(roles=("serve", "client")):
        restarts.append(1)
        assert tuple(roles) == (rt.CLIENT,)   # the calls go out through the client Tor

    monkeypatch.setattr(rt, "restart", restart)
    monkeypatch.setattr(service, "_TOR_RESTARTED", {"at": -1e9})
    monkeypatch.setattr(fc, "_TOR", {"since": None, "failures": 0})
    # It restarts through the guarded restart: Friend Houses on and running.
    from types import SimpleNamespace

    from domovoi.friend_houses import back_lookup

    back_lookup._reset_for_tests()
    monkeypatch.setattr(service, "_LOCK", asyncio.Lock())
    monkeypatch.setattr(service, "_STATE", {**service._STATE, "status": "on",
                                            "applied": SimpleNamespace(run=True)})
    t0 = time.monotonic() - fc.TOR_STUCK_AFTER_SEC - 1
    # An offline friend answers quickly: never counted.
    for _ in range(10):
        fc.tor_failed("onion descriptor not found", now=t0)
    await service._tor_watch()
    assert not fc.tor_looks_stuck() and restarts == []
    # Time-outs, but one call got through since: not stuck.
    for _ in range(5):
        fc.tor_failed("timed out", now=t0)
    fc.tor_ok()
    await service._tor_watch()
    assert restarts == []
    # Ten minutes of nothing but time-outs: restarted once, then not again
    # for half an hour.
    for _ in range(fc.TOR_STUCK_FAILURES):
        fc.tor_failed("onion introduction timed out", now=t0)
    assert fc.tor_looks_stuck()
    await service._tor_watch()
    assert restarts == [1] and not fc.tor_looks_stuck()
    for _ in range(fc.TOR_STUCK_FAILURES):
        fc.tor_failed("timed out", now=t0)
    await service._tor_watch()
    assert restarts == [1]



# ─── Testing r22: Docker busy or slow, said plainly ──────────────────────


async def test_a_listener_removal_already_in_progress_is_waited_for_not_reported(monkeypatch) -> None:
    from domovoi.friend_houses import listener_runtime as lrt

    calls: list = []

    async def docker(*args, timeout=60.0, stdin=None):
        calls.append(args[0])
        if args[0] == "rm":
            return 1, "", "Error response from daemon: removal of container x is already in progress"
        return (0, "abc", "") if calls.count("inspect") < 3 else (1, "", "No such object")

    monkeypatch.setattr(lrt, "_docker", docker)
    monkeypatch.setattr(lrt, "container", lambda: "domovoi-fh-listener-x")
    await lrt.remove()                     # no DockerFailed
    assert calls[0] == "rm" and calls.count("inspect") == 3


async def test_a_slow_docker_during_a_reconcile_is_one_plain_warning(monkeypatch, caplog) -> None:
    import logging

    from domovoi.friend_houses import service
    from domovoi.friend_houses.tor_runtime import DockerFailed

    async def slow():
        raise DockerFailed("docker kill took longer than 15 s")

    retried: list = []
    monkeypatch.setattr(service, "_reconcile", slow)
    monkeypatch.setattr(service, "_retry_reconcile_later", lambda: retried.append(1))
    monkeypatch.setattr("domovoi.friend_houses.direct_service.schedule_reconcile", lambda: None)
    caplog.set_level(logging.INFO)
    await service.reconcile()
    assert retried == [1]
    assert "took longer than 15 s" in caplog.text and "Traceback" not in caplog.text
    assert not any(r.exc_info for r in caplog.records)



# ─── Testing r23: the listener's CAPS memory follows the friendship ──────


def test_a_house_whose_entry_changed_has_its_next_caps_reported(tmp_path, monkeypatch) -> None:
    """A CAPS identical to the last one reported for a house is reported
    only within the hourly budget; that memory used to outlive the
    friendship, so a re-friended house's first CAPS never reached core
    (while its PING was answered). An entry change starts it afresh."""
    import json as _json
    import time as _time

    from domovoi.friend_houses import plugin_wire as pw

    keys = fid.create(tmp_path / "k.json")
    them = fid.create(tmp_path / "t.json")
    state = fl.State(tmp_path, keys, pq_ok=False)
    path = tmp_path / fl.FRIENDS_FILE

    def write(entry):
        path.write_text(_json.dumps({them.session_key.hex(): entry}), encoding="utf-8")
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))   # a new mtime
        state.peers()

    monkeypatch.setattr(pw, "CAPS_PER_HOUR", 2)
    write({"house": them.house_key.hex(), "pending": False})
    caps = pw.Caps(4, ("core_unfriend",))
    assert state.caps_reportable(them.house_key, caps)
    assert state.caps_reportable(them.house_key, caps) and state.caps_reportable(them.house_key, caps)
    assert not state.caps_reportable(them.house_key, caps)      # a true repeat, over budget
    # Removed, asked again, friends again: each change starts afresh.
    path.write_text("{}", encoding="utf-8")
    os.utime(path, ns=(_time.time_ns(), _time.time_ns() + 2_000_000))
    state.peers()
    write({"house": them.house_key.hex(), "pending": False})
    assert state.caps_reportable(them.house_key, caps)



# ─── the test-only [rend]info log switch (Security, 2026-12-16) ──────────


def test_the_rend_log_switch_off_leaves_the_torrc_as_it_was(monkeypatch) -> None:
    w = tc.wanted(enabled=True, internet_policy="always", friends=2, open_invites=0, shards=(0,),
                  away_on=True, away_phones=1)
    monkeypatch.delenv(tc.REND_INFO_LOG_ENV, raising=False)
    off = tc.render_torrc(w)
    assert "[rend]" not in off and "SafeLogging" not in off
    for other in ("0", "yes", "true", " 2 "):
        monkeypatch.setenv(tc.REND_INFO_LOG_ENV, other)
        assert tc.render_torrc(w) == off and not tc.warn_if_test_rend_log()


def test_the_rend_log_switch_on_adds_exactly_one_fixed_line_to_the_serving_tor(monkeypatch, caplog) -> None:
    w = tc.wanted(enabled=True, internet_policy="always", friends=2, open_invites=0, shards=(0,),
                  away_on=True, away_phones=1)
    monkeypatch.delenv(tc.REND_INFO_LOG_ENV, raising=False)
    off, client_off = tc.render_torrc(w), tc.render_client_torrc(w)
    monkeypatch.setenv(tc.REND_INFO_LOG_ENV, "1")
    on = tc.render_torrc(w)
    added = [line for line in on.splitlines() if line not in off.splitlines()]
    assert added == ["Log [rend]info stdout"] and len(on.splitlines()) == len(off.splitlines()) + 1
    assert "SafeLogging" not in on
    assert tc.render_client_torrc(w) == client_off           # never the client Tor's
    caplog.set_level("WARNING")
    assert tc.warn_if_test_rend_log() and "only for test houses" in caplog.text


def test_main_onion_and_bridges_stay_restarts_everything_else_reloads() -> None:
    """plan_change for every pair Security reads (AWAY-RESTART-STALL)."""
    def w(*, friends=1, shards=(0,), phones=0, invites=0, disguise=()):
        return tc.wanted(enabled=True, internet_policy="always", friends=friends, open_invites=invites,
                         shards=shards, away_on=True, away_phones=phones, disguise=disguise)

    none = w(friends=0, phones=1)                 # Tor runs for away alone
    assert tc.plan_change(none, w(phones=1)) == "restart"                     # main onion coming
    assert tc.plan_change(w(phones=1), none) == "restart"                     # main onion going
    assert tc.plan_change(w(), w(disguise=("UseBridges 1",))) == "restart"    # bridges
    assert tc.plan_change(w(), w(shards=(0, 1))) == "reload"                  # shard coming
    assert tc.plan_change(w(shards=(0, 1)), w()) == "reload"                  # shard going
    assert tc.plan_change(w(), w(phones=1)) == "reload"                       # away coming
    assert tc.plan_change(w(phones=1), w()) == "reload"                       # away going
    assert tc.plan_change(w(), w(invites=1)) == "reload"                      # pairing
    assert tc.plan_change(w(friends=0, invites=1), w(phones=1)) == "restart"  # main coming wins


async def test_a_close_before_message_2_is_told_apart_on_the_classic_handshake_too(tmp_path) -> None:
    """Review of #269 (L3): the DFH1 call, also the fallback's."""
    us, them = fid.create(tmp_path / "us.json"), fid.create(tmp_path / "them.json")
    hello = fs.Hello(us.address_statement(bytes([8]) * 32, int(time.time())), b"\x01" * 8)

    async def close(reader, writer):
        await reader.read(8)
        writer.close()

    server = await asyncio.start_server(close, "127.0.0.1", 0)
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
        with pytest.raises(fs.ClosedBeforeAnswer):
            await fs.initiate(reader, writer, keys=us, me=hello,
                              friend=fs.Friend(them.house_key, them.session_key))
        writer.close()
