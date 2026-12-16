"""Round 8 final review, STRANGER lane: R8M-STRANGER-1, -4, -5, -7."""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest
from sqlalchemy import text

from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import pairing as fp
from domovoi.friend_houses import service as svc
from domovoi.friend_houses import store
from domovoi.friend_houses import tor_config as tc
from domovoi.tests.conftest import requires_db
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: F401  (autouse)
from domovoi.tests.test_friend_houses_close import house  # noqa: F401
from domovoi.tests.test_friend_houses_pairing import _asker, _file, _open_run


# ─── R8M-STRANGER-1: one key file per onion ───────────────────────────────


def _peer(pid: str, n: int, onion: bytes) -> svc._Peer:
    friend = not pid.startswith("bye")
    return svc._Peer(pid, bytes([n + 1]) * 32 if friend else b"", bytes([n + 60]) * 32, onion,
                     bytes([n + 20]) * 32, bytes([n + 40]) * 32, False, outbound_only=not friend)


def _key_files(folder: tc.TorFolder) -> list[str]:
    return sorted(p.name for p in (folder.data / "clientauth").glob("*.auth_private"))


def test_stranger_1_a_friend_and_a_removed_house_naming_one_onion_get_one_key_file(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    onion = bytes([77]) * 32
    peers = [_peer("byeaaaa", 1, onion), _peer("f1", 2, onion), _peer("f2", 3, bytes([78]) * 32)]
    # A friend whose random id happens to begin "bye" is still a friend.
    lucky = svc._Peer("byefriend", bytes([9]) * 32, bytes([70]) * 32, bytes([77]) * 32, bytes([29]) * 32,
                      bytes([49]) * 32, False)
    gone = _peer("byebbbb", 8, bytes([77]) * 32)
    tc.TorFolder(tmp_path / "lucky").ensure()
    svc._sync_key_files(tc.TorFolder(tmp_path / "lucky"), [gone, lucky])
    assert _key_files(tc.TorFolder(tmp_path / "lucky")) == ["byefriend.auth_private"]
    svc._sync_key_files(folder, peers)
    assert _key_files(folder) == ["f1.auth_private", "f2.auth_private"]  # the friend wins, whatever the order
    # And on every other run: nothing writes a second file for that onion.
    svc._sync_key_files(folder, list(reversed(peers)), remove=False)
    assert _key_files(folder) == ["f1.auth_private", "f2.auth_private"]


def test_a_named_address_never_outranks_a_removed_houses_notice_for_one_onion(tmp_path) -> None:
    """Security, round 8f: a claim (an address a friend only named) sorts
    after every other peer, a removed house's waiting notice included,
    whatever the order the peers are built in."""
    onion = bytes([77]) * 32
    claim = svc._Peer("adr" + "ab" * 12, bytes([5]) * 32, bytes([65]) * 32, onion, bytes([25]) * 32,
                      bytes([45]) * 32, False, outbound_only=True, claim=True)
    for order in ([claim, _peer("byeaaaa", 1, onion)], [_peer("byeaaaa", 1, onion), claim]):
        folder = tc.TorFolder(tmp_path / str(len(list(tmp_path.iterdir()))))
        folder.ensure()
        svc._sync_key_files(folder, order)
        assert _key_files(folder) == ["byeaaaa.auth_private"]


async def test_a_named_address_is_tried_apart_from_the_call(monkeypatch) -> None:
    """Security, round 8f: the try at a named address never sits in front
    of this house's own call to the kept address, and one runs per friend."""
    from domovoi.friend_houses import messages
    from domovoi.friend_houses import presence

    hk = b"h" * 32
    gate = asyncio.Event()
    tries: list[bytes] = []
    flushed: list[bytes] = []

    async def slow_try(f, keys, hello):
        tries.append(bytes(f.house_key))
        await gate.wait()
        return True

    async def flush_now(key):
        flushed.append(key)

    monkeypatch.setattr(presence, "pending_for", lambda key: object())
    monkeypatch.setattr(presence, "verify_pending", slow_try)
    monkeypatch.setattr(messages, "_flush_now", flush_now)
    f = type("F", (), {"house_key": hk})()
    presence.verify_pending_apart(f, None, None)      # returns at once: nothing awaited
    presence.verify_pending_apart(f, None, None)      # one at a time per friend
    await asyncio.sleep(0)
    assert tries == [hk] and flushed == []
    gate.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert flushed == [hk] and hk not in presence._VERIFYING


def test_the_dial_and_the_flush_do_not_await_the_try() -> None:
    import inspect

    from domovoi.friend_houses import messages
    from domovoi.friend_houses import presence

    assert "await verify_pending(" not in inspect.getsource(presence._dial)
    assert "verify_pending_apart(" in inspect.getsource(presence._dial)
    assert "await _presence.verify_pending(" not in inspect.getsource(messages._flush_once)
    assert "verify_pending_apart(" in inspect.getsource(messages._flush_once)


def test_stranger_1_a_friend_arriving_on_a_waiting_notices_onion_takes_the_file_without_a_second(tmp_path) -> None:
    folder = tc.TorFolder(tmp_path)
    folder.ensure()
    onion = bytes([77]) * 32
    svc._sync_key_files(folder, [_peer("byeaaaa", 1, onion)])
    assert _key_files(folder) == ["byeaaaa.auth_private"]
    # The add-only pass (keys that go are removed after the torrc) must not leave both.
    svc._sync_key_files(folder, [_peer("byeaaaa", 1, onion), _peer("f1", 2, onion)], remove=False)
    files = _key_files(folder)
    assert files == ["f1.auth_private"]
    contents = [p.read_text() for p in (folder.data / "clientauth").glob("*.auth_private")]
    assert len({c.split(":")[0] for c in contents}) == len(contents)  # no two name one onion


@requires_db
async def test_stranger_1_address_clash_sees_a_removed_houses_waiting_notice(house) -> None:  # noqa: F811
    removed_key, onion, session = os.urandom(32), os.urandom(32), os.urandom(32)
    async with fr._db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_goodbyes (house_key, friend_name, session_key, onion_key, msg_id, envelope) "
            "VALUES (:h, 'x', :k, :o, :m, '\\x00')"),
            {"h": removed_key, "k": session, "o": onion, "m": os.urandom(16)})
    async with fr._db() as s:
        # another house naming the removed house's onion, or its session key: refused
        assert await store.address_clash(s, os.urandom(32), onion, os.urandom(32))
        assert await store.address_clash(s, os.urandom(32), os.urandom(32), session)
        # the removed house's own key, and unrelated addresses: no clash
        assert not await store.address_clash(s, removed_key, onion, session)
        assert not await store.address_clash(s, os.urandom(32), os.urandom(32), os.urandom(32))


# ─── R8M-STRANGER-4: the container holds only what it uses ────────────────


def test_stranger_4_the_listeners_key_file_has_no_signing_or_ml_dsa_seed(tmp_path) -> None:
    keys = fid.create(tmp_path / "house-keys.json")
    assert keys.mldsa_seed is not None
    path = fid.write_listener_keys(keys, tmp_path / "listener-keys.json")
    raw = path.read_text()
    doc = json.loads(raw)
    assert set(doc) == {"schema", "session_private", "house_key"}
    assert fid._b64(keys.house_seed) not in raw and fid._b64(keys.mldsa_seed) not in raw
    back = fid.load_listener(path)
    assert back is not None and back.house_key == keys.house_key
    assert back.session_key == keys.session_key and back.session_private == keys.session_private
    assert not hasattr(back, "sign") and not hasattr(back, "invite_secret")
    # the full key file is not a listener key file, nor the other way round
    assert fid.load_listener(tmp_path / "house-keys.json") is None
    assert fid.load(path) is None


def test_stranger_4_the_listener_command_mounts_the_reduced_file(tmp_path, monkeypatch) -> None:
    full = tmp_path / "us" / "house-keys.json"
    keys = fid.create(full)
    monkeypatch.setattr(fid, "keys_path", lambda: full)
    monkeypatch.setitem(svc._LISTENER, "mode", (True, False))
    monkeypatch.setitem(svc._LISTENER, "image", "sha256:img")
    command = svc._listener_command(tc.TorFolder(tmp_path / "tor"))
    mounted = [a for a in command if a.endswith(":/etc/fh/house-keys.json:ro") or "listener-keys.json" in a]
    assert mounted and all("listener-keys.json" in a and "house-keys.json:" not in a.split("listener-keys.json")[0]
                           for a in mounted)
    assert not any(a.startswith(str(full)) for a in command)
    doc = json.loads((full.parent / "listener-keys.json").read_text())
    assert "house_seed" not in doc and "mldsa65_seed" not in doc and keys.session_private


def test_stranger_4_core_hands_over_each_open_files_derived_secret(tmp_path, monkeypatch) -> None:
    full = tmp_path / "us" / "house-keys.json"
    keys = fid.create(full)
    monkeypatch.setattr(fid, "keys_path", lambda: full)
    monkeypatch.setattr(svc, "_listener_folder", lambda: tmp_path / "l")
    invite = os.urandom(16)
    svc._write_invites({invite.hex(): 4_000_000_000.0}, {invite.hex(): 3}, {invite.hex(): 2})
    listed = json.loads((tmp_path / "l" / fl.INVITES_FILE).read_text())
    assert listed[invite.hex()] == {"expires": 4_000_000_000.0, "version": 3, "tries": 2,
                                    "secret": keys.invite_secret(invite).hex()}
    state = fl.State(tmp_path / "l", fid.load_listener(fid.write_listener_keys(keys, tmp_path / "lk.json")))
    assert state.invite_secret(invite) == keys.invite_secret(invite)
    with pytest.raises(fp.PairingRefused):
        state.invite_secret(os.urandom(16))  # no secret for a file core didn't list


async def test_stranger_4_a_pairing_runs_on_the_reduced_keys_and_the_listed_secret(tmp_path) -> None:
    a_keys, f = _file(tmp_path)
    b_keys, _ = _asker(tmp_path)
    reduced = fid.load_listener(fid.write_listener_keys(a_keys, tmp_path / "lk.json"))
    folder = tmp_path / "listener"
    folder.mkdir()
    listed = {f.invite_id.hex(): {"expires": time.time() + 86400, "version": 2, "tries": 0,
                                  "secret": a_keys.invite_secret(f.invite_id).hex()}}
    (folder / fl.INVITES_FILE).write_text(json.dumps(listed), encoding="utf-8")
    state = fl.State(folder, reduced)
    server = await asyncio.start_server(lambda r, w: fl.handle_pairing(r, w, state), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        w, nonce = await _open_run(port, b_keys, f)
        assert await nonce()  # the inviter answered: it had the secret and the session key
        w.close()
        await asyncio.sleep(0.05)
    # Without the listed secret the reduced listener can't answer at all.
    listed[f.invite_id.hex()].pop("secret")
    (folder / fl.INVITES_FILE).write_text(json.dumps(listed), encoding="utf-8")
    state = fl.State(folder, reduced)
    server = await asyncio.start_server(lambda r, w: fl.handle_pairing(r, w, state), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        w, nonce = await _open_run(port, b_keys, f)
        assert not await nonce()
        w.close()
        await asyncio.sleep(0.05)


# ─── R8M-STRANGER-5: the tries survive the listener ───────────────────────


def _state_with_tries(tmp_path, tries: int, keys=None) -> tuple[fl.State, bytes]:
    folder = tmp_path / "listener"
    folder.mkdir(exist_ok=True)
    invite = b"\x33" * 16
    (folder / fl.INVITES_FILE).write_text(json.dumps(
        {invite.hex(): {"expires": time.time() + 86400, "version": 2, "tries": tries}}), encoding="utf-8")
    return fl.State(folder, keys), invite


def test_stranger_5_a_new_listener_starts_with_the_tries_core_kept(tmp_path) -> None:
    state, invite = _state_with_tries(tmp_path, fp.ABANDONED_MAX)
    assert not state.invite_open(invite)  # used up in an earlier life: still closed after a start
    fresh = tmp_path / "two"
    fresh.mkdir()
    state2, invite2 = _state_with_tries(fresh, 2)
    assert state2.invite_open(invite2) and state2.start_try(invite2)
    assert state2.end_try(invite2, counts=True) is True  # the one try left was the third: closed


def test_stranger_5_a_run_that_ends_before_the_nonce_still_gives_its_place_back(tmp_path) -> None:
    state, invite = _state_with_tries(tmp_path, 1)
    assert state.start_try(invite)
    assert state.end_try(invite, counts=False) is False
    assert state._abandoned[invite] == 1  # core's earlier try stays; this one was returned


async def test_stranger_5_a_broken_off_run_is_reported_for_core_to_count(tmp_path, capsys) -> None:
    a_keys, f = _file(tmp_path)
    b_keys, _ = _asker(tmp_path)
    state, _ = _state_with_tries(tmp_path, 0, a_keys)
    (tmp_path / "listener" / fl.INVITES_FILE).write_text(json.dumps(
        {f.invite_id.hex(): {"expires": time.time() + 86400, "version": 2, "tries": 0}}), encoding="utf-8")
    server = await asyncio.start_server(lambda r, w: fl.handle_pairing(r, w, state), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        w, nonce = await _open_run(port, b_keys, f)
        assert await nonce()
        w.close()
        await asyncio.sleep(0.1)
    events = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    assert events == [{"event": "try_used", "invite": f.invite_id.hex()}]


@requires_db
async def test_stranger_5_core_keeps_the_count_and_closes_the_file_at_three(house) -> None:  # noqa: F811
    made = await fr.make_invite()
    invite = made["id"]
    for n in range(1, fp.ABANDONED_MAX):
        await fr.on_event({"event": "try_used", "invite": invite})
        async with fr._db() as s:
            assert (await fr.invite_tries(s)).get(invite) == n
            assert await store.invite_open(s, invite)
    await fr.on_event({"event": "try_used", "invite": invite})  # the third
    async with fr._db() as s:
        assert not await store.invite_open(s, invite)
    # An event naming a file that isn't open counts nothing.
    await fr.on_event({"event": "try_used", "invite": "e" * 32})
    async with fr._db() as s:
        assert "e" * 32 not in await fr.invite_tries(s)


# ─── R8M-STRANGER-7: a removed house may send CAPS and PING only ──────────


def test_stranger_7_accept_is_not_taken_from_a_leaving_house() -> None:
    import inspect

    src = inspect.getsource(fl.handle_main) if hasattr(fl, "handle_main") else inspect.getsource(fl)
    assert "kind is fs.Kind.ACCEPT and not peer.leaving" in src
