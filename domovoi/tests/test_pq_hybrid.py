"""Hybrid (X25519 + ML-KEM-768) Friend Houses and away chat, without a
database (design note PQ-HYBRID; docs/FRIEND_HOUSES_WIRE.md "Hybrid
handshakes").

Known answers (the shared vector file, OpenSSL against the reference), the
combiner, the handshakes over loopback (DFH2, DFP3, DAC2), the rekeying,
the old/new version matrix and every downgrade case of the note's section
10 that needs no database (the database ones are in test_pq_hybrid_db.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from types import SimpleNamespace as NS

import pytest
from cryptography.hazmat.primitives.asymmetric import mlkem
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from domovoi.away import listener as al
from domovoi.away import wire
from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import friend_file as ff
from domovoi.friend_houses import hybrid
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import pairing as fp
from domovoi.friend_houses import plugin_wire as pw
from domovoi.friend_houses import pq
from domovoi.friend_houses import pq_labels
from domovoi.friend_houses import session as fs
from domovoi.friend_houses.noise import CipherState, Handshake, NoiseError
from domovoi.tests import mlkem_ref as ref
from domovoi.tests.waiting import Served

ROOT = Path(__file__).resolve().parents[2]
VECTORS = json.loads((ROOT / "domovoi" / "tests" / "vectors" / "pq_hybrid.json").read_text(encoding="utf-8"))
B = bytes.fromhex


def _seq(start: int, n: int) -> bytes:
    return bytes((start + i) % 256 for i in range(n))


# ─── the vector file and ML-KEM known answers ─────────────────────────────


def test_the_vector_file_is_what_the_generator_makes() -> None:
    spec = importlib.util.spec_from_file_location("gen_pq_vectors", ROOT / "scripts" / "dev" / "gen_pq_vectors.py")
    gen = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(gen)
    assert (ROOT / "domovoi" / "tests" / "vectors" / "pq_hybrid.json").read_text(encoding="utf-8") == gen.build()


def test_keygen_from_seed_matches_openssl() -> None:
    for v in VECTORS["mlkem768"]:
        private, ek = pq.from_seed(B(v["d"]) + B(v["z"]))
        assert ek.hex() == v["ek"]
        assert private.private_bytes_raw() == B(v["d"]) + B(v["z"])
        dk = ref.keygen(B(v["d"]), B(v["z"]))[1]
        assert hashlib.sha256(dk).hexdigest() == v["dk_sha256"]
        assert ref.encaps(ek, B(v["m"])) == (B(v["ss"]), B(v["ct"]))


def test_decapsulation_known_answers_and_implicit_rejection() -> None:
    for v in VECTORS["mlkem768"]:
        private, _ = pq.from_seed(B(v["d"]) + B(v["z"]))
        assert pq.decapsulate(private, B(v["ct"])).hex() == v["ss"]
    for v in VECTORS["mlkem768_implicit_reject"]:
        private, _ = pq.from_seed(B(v["d"]) + B(v["z"]))
        # FIPS 203: a wrong ciphertext gives J(z || c), never an error (a
        # Kyber round-3 library fails exactly here).
        assert pq.decapsulate(private, B(v["ct"])).hex() == v["ss"]


def test_every_invalid_encapsulation_key_is_refused_before_encapsulating() -> None:
    assert VECTORS["invalid_ek"]
    for v in VECTORS["invalid_ek"]:
        with pytest.raises(pq.PQRefused):
            pq.encapsulate(B(v["ek"]))


def test_wrong_length_ciphertext_is_refused() -> None:
    private, _ = pq.generate()
    for size in (0, pq.CT_SIZE - 1, pq.CT_SIZE + 1):
        with pytest.raises(pq.PQRefused):
            pq.decapsulate(private, bytes(size))


def test_the_reference_agrees_with_openssl_on_random_inputs() -> None:
    for _ in range(3):
        d_z, m = os.urandom(64), os.urandom(32)
        ek, dk = ref.keygen(d_z[:32], d_z[32:])
        private, ek2 = pq.from_seed(d_z)
        assert ek == ek2
        ss, ct = ref.encaps(ek, m)
        assert pq.decapsulate(private, ct) == ss
        ss2, ct2 = pq.encapsulate(ek)
        assert ref.decaps(dk, ct2) == ss2


@pytest.mark.parametrize("v", VECTORS["mlkem768_official"]["acvp"] or [],
                         ids=lambda v: str(v.get("tcId", "")))
def test_official_vectors_when_present(v) -> None:  # pragma: no cover — run once the files are added
    private, ek = pq.from_seed(B(v["d"]) + B(v["z"]))
    assert ek.hex() == v["ek"]


# ─── the combiner, rekey, and the handshake vectors ──────────────────────


def test_combiner_vectors() -> None:
    for v in VECTORS["combiner"]:
        ek, ct = B(v["ek"]), B(v["ct"])
        assert hashlib.sha256(ek).hexdigest() == v["ek_sha256"]
        k1, k2, hpq = pq.combine(B(v["ss_kem"]), B(v["ck"]), B(v["h"]), ek, ct, v["label"].encode())
        assert (k1.hex(), k2.hex(), hpq.hex()) == (v["k_i2r"], v["k_r2i"], v["h_pq"])


def test_combiner_refuses_unknown_labels_and_sizes() -> None:
    with pytest.raises(ValueError):
        pq.combine(bytes(32), bytes(32), bytes(32), b"", b"", b"other")
    with pytest.raises(ValueError):
        pq.combine(bytes(31), bytes(32), bytes(32), b"", b"", pq.LABEL_SESSION)


def test_combiner_depends_on_both_secrets() -> None:
    ek, ct = bytes(pq.EK_SIZE), bytes(pq.CT_SIZE)
    base = pq.combine(bytes(32), bytes(32), bytes(32), ek, ct, pq.LABEL_SESSION)
    assert pq.combine(b"\x01" + bytes(31), bytes(32), bytes(32), ek, ct, pq.LABEL_SESSION) != base
    assert pq.combine(bytes(32), b"\x01" + bytes(31), bytes(32), ek, ct, pq.LABEL_SESSION) != base
    assert pq.combine(bytes(32), bytes(32), bytes(32), ek, ct, pq.LABEL_AWAY) != base


def test_combiner_refuses_a_wrong_sized_ek_or_ct() -> None:
    """R8M-HANDSHAKES-8: the same two checks as the Rust and Kotlin combiners."""
    ek, ct = bytes(pq.EK_SIZE), bytes(pq.CT_SIZE)
    pq.combine(bytes(32), bytes(32), bytes(32), ek, ct, pq.LABEL_SESSION)
    for bad_ek, bad_ct in ((ek[:-1], ct), (ek + b"\0", ct), (ek, ct[:-1]), (ek, ct + b"\0"), (b"", b"")):
        with pytest.raises(ValueError):
            pq.combine(bytes(32), bytes(32), bytes(32), bad_ek, bad_ct, pq.LABEL_SESSION)


def test_rekey_vectors() -> None:
    for v in VECTORS["rekey"]:
        cs = CipherState(B(v["k"]))
        cs.rekey()
        assert cs._key.hex() == v["rekeyed"]


@pytest.mark.parametrize("v", VECTORS["handshakes"], ids=lambda v: v["name"])
def test_handshake_vectors_from_both_sides(v) -> None:
    """The caller with real decapsulation from the seed; the answerer with
    the vector's ciphertext and secret given (OpenSSL can't fix the
    encapsulation randomness)."""
    pattern = v["pattern"].split("_")[1]
    psk = B(v["psk"]) if v["psk"] else None
    s_i = X25519PrivateKey.from_private_bytes(B(v["initiator_static"]))
    s_r = X25519PrivateKey.from_private_bytes(B(v["responder_static"]))
    init = Handshake(pattern, initiator=True, prologue=v["prologue"].encode(), static=s_i,
                     remote_static=fid.public_bytes(s_r), psk=psk,
                     ephemeral=X25519PrivateKey.from_private_bytes(B(v["initiator_ephemeral"])))
    resp = Handshake(pattern, initiator=False, prologue=v["prologue"].encode(), static=s_r,
                     ephemeral=X25519PrivateKey.from_private_bytes(B(v["responder_ephemeral"])))
    private, ek = pq.from_seed(B(v["mlkem_seed"]))
    assert hashlib.sha256(ek).hexdigest() == v["ek_sha256"]
    msg1 = init.write_message(B(v["payload1"]) + bytes([pq.PQ_VERSION]) + ek)
    assert msg1.hex() == v["msg1"]
    assert resp.read_message(msg1)[-pq.EK_SIZE:] == ek
    if psk is not None:
        resp.provide_psk(psk)
    msg2 = resp.write_message(B(v["payload2"]) + B(v["ct"]))
    assert msg2.hex() == v["msg2"]
    ct = init.read_message(msg2)[-pq.CT_SIZE:]
    ss = pq.decapsulate(private, ct)
    assert ss.hex() == v["ss_kem"]
    assert init.chaining_key.hex() == v["ck"] and init.handshake_hash.hex() == v["h"]
    label = v["label"].encode()
    ti, tr = init.hybrid_transport(ss, ek, ct, label), resp.hybrid_transport(B(v["ss_kem"]), ek, ct, label)
    assert ti.handshake_hash.hex() == v["h_pq"] and ti.hybrid
    for n, f in enumerate(v["frames_i2r"]):
        assert ti.encrypt(B(f["plain"])).hex() == f["cipher"]
        assert tr.decrypt(B(f["cipher"])).hex() == f["plain"]
        if n + 1 == v["rekey_after"]["i2r"]:
            ti.rekey_send()
            tr.rekey_recv()
    for f in v["frames_r2i"]:
        assert tr.encrypt(B(f["plain"])).hex() == f["cipher"]
        assert ti.decrypt(B(f["cipher"])).hex() == f["plain"]


def test_a_flipped_ciphertext_completes_the_handshake_but_the_first_frame_fails() -> None:
    v = VECTORS["handshakes"][0]
    s_i, s_r = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    init = Handshake("IK", initiator=True, prologue=b"p", static=s_i, remote_static=fid.public_bytes(s_r))
    resp = Handshake("IK", initiator=False, prologue=b"p", static=s_r)
    private, ek = pq.generate()
    resp.read_message(init.write_message(ek))
    ss, ct = pq.encapsulate(ek)
    bad = bytes([ct[0] ^ 1]) + ct[1:]
    init.read_message(resp.write_message(bad))
    ti = init.hybrid_transport(pq.decapsulate(private, bad), ek, bad, pq.LABEL_SESSION)
    tr = resp.hybrid_transport(ss, ek, bad, pq.LABEL_SESSION)
    with pytest.raises(NoiseError):
        tr.decrypt(ti.encrypt(b"\x10" + bytes(8)))
    assert v  # the vector file's own flipped-ct cases are in mlkem768_implicit_reject


def test_the_start_up_check(monkeypatch) -> None:
    assert pq.self_check(force=True) is True

    def broken():
        raise pq.PQUnavailable("no ML-KEM here")

    monkeypatch.setattr(pq, "generate", broken)
    assert pq.self_check(force=True) is False  # logged, never raised
    monkeypatch.undo()
    assert pq.self_check(force=True) is True


def test_the_start_up_check_catches_a_wrong_known_answer(monkeypatch) -> None:
    monkeypatch.setattr(pq, "_KAT_SS", "00" * 32)
    assert pq.self_check(force=True) is False
    monkeypatch.undo()
    assert pq.self_check(force=True) is True


# ─── statements ───────────────────────────────────────────────────────────


def _house(tmp_path, name: str, onion: bytes | None = None) -> SimpleNamespace:
    keys = fid.create(tmp_path / f"{name}.json")
    onion = onion or bytes([len(name)]) * 32
    return SimpleNamespace(
        keys=keys, onion=onion,
        h1=fs.Hello(keys.address_statement(onion, 1_800_000_000), b"\x02" * 8),
        h2=fs.Hello(keys.address_statement_v2(onion, 1_800_000_000), b"\x02" * 8),
        friend=fs.Friend(keys.house_key, keys.session_key))


def test_statement_v2_vector_and_round_trip(tmp_path) -> None:
    v = VECTORS["statement_v2"]
    st = fid.AddressStatement.parse(B(v["statement"]))
    assert st is not None and st.version == 2 and st.hybrid
    assert len(B(v["statement"])) == fid.STATEMENT_V2_SIZE == 202
    keys = fid.HouseKeys(B(v["house_seed"]), B(v["session_private"]), None, B(v["mldsa65_seed"]))
    assert st.pq_commit.hex() == v["mldsa65_public_sha256"] == keys.pq_commit.hex()


def test_statement_v2_needs_its_own_context_and_known_flags(tmp_path) -> None:
    us = _house(tmp_path, "us")
    st = us.h2.statement
    # The same body signed under the v1 context isn't a v2 statement.
    forged = st.body() + us.keys.sign(fid.CTX_ADDRESS, st.body())
    assert fid.AddressStatement.parse(forged) is None
    flags = fid.AddressStatement(st.house_key, st.session_key, st.onion_key, st.issued_at, b"", 2, 0x02,
                                 st.pq_commit)
    odd = flags.body() + us.keys.sign(fid.CTX_ADDRESS_V2, flags.body())
    assert fid.AddressStatement.parse(odd) is None
    assert fid.AddressStatement.parse(us.h1.statement.to_bytes()).version == 1


def test_new_key_files_hold_the_mldsa_key_and_old_ones_get_it_added(tmp_path) -> None:
    keys = fid.create(tmp_path / "k.json")
    assert keys.mldsa_seed is not None and fid.load(tmp_path / "k.json").pq_commit == keys.pq_commit
    doc = json.loads((tmp_path / "k.json").read_text())
    doc.pop("mldsa65_seed")
    doc.pop("pq_commit")
    (tmp_path / "old.json").write_text(json.dumps(doc))
    old = fid.load(tmp_path / "old.json")
    assert old.mldsa_seed is None
    new = fid.add_mldsa(old)
    again = fid.load(tmp_path / "old.json")
    assert again.mldsa_seed == new.mldsa_seed and again.house_seed == old.house_seed
    assert fid.add_mldsa(again).mldsa_seed == again.mldsa_seed  # never replaced


def test_whole_house_backup_carries_both_mldsa_keys(tmp_path) -> None:
    from domovoi.house_backup import contents

    home = tmp_path / "home"
    fid.create(home / "friend-houses" / "house-keys.json")
    (home / "server-identity-pq.json").write_text("{}")
    rels = {rel for _, rel, _ in contents.walk_files(home, skip_dirs=[], skip_rel=contents.home_skipped)}
    assert "friend-houses/house-keys.json" in rels and "server-identity-pq.json" in rels
    assert not any(s == "friend-houses" or "friend-houses".startswith(s + "/") for s in contents.HOME_SKIP)
    # The restored copy is the same key.
    restored = tmp_path / "restored.json"
    restored.write_bytes((home / "friend-houses" / "house-keys.json").read_bytes())
    assert fid.load(restored).pq_commit == fid.load(home / "friend-houses" / "house-keys.json").pq_commit


# ─── DFH2 sessions over loopback ──────────────────────────────────────────


async def _answerer(us, *, friend_for, hybrid: bool = True, served: list | None = None):
    async def handle(reader, writer):
        try:
            sess = await fs.respond(reader, writer, keys=us.keys, me=us.h1, friend_for=friend_for,
                                    me_v2=us.h2 if hybrid else None)
            if served is not None:
                served.append(sess)
            while True:
                kind, body = await sess.recv(timeout=10)
                if kind is fs.Kind.PING:
                    await sess.send(fs.Kind.PONG, body)
        except (fs.SessionRefused, ConnectionError) as e:
            if served is not None:
                served.append(e)
        finally:
            writer.close()

    counted = Served(handle)
    server = await asyncio.start_server(counted, "127.0.0.1", 0)
    server.counted = counted
    return server


def _port(server) -> int:
    return server.sockets[0].getsockname()[1]


async def _dial(port, them, *, hybrid=True, friend=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    return await fs.initiate(r, w, keys=them.keys, me=them.h2 if hybrid else them.h1,
                             friend=friend, hybrid=hybrid)


def _known(*houses):
    async def friend_for(session_key):
        for h in houses:
            if h.keys.session_key == session_key:
                return h.friend
        return None
    return friend_for


async def test_dfh2_round_trip_is_hybrid(tmp_path) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    served: list = []
    server = await _answerer(us, friend_for=_known(them), served=served)
    async with server:
        sess = await _dial(_port(server), them, friend=us.friend)
        assert sess.hybrid and sess.peer.statement.version == 2
        await sess.ping(timeout=10)
        await sess.close()
    assert served[0].hybrid and served[0].handshake_hash == sess.handshake_hash


async def test_dfh2_rekeys_by_frames_and_by_time(tmp_path, monkeypatch) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    monkeypatch.setattr(pq, "REKEY_FRAMES", 3)
    server = await _answerer(us, friend_for=_known(them))
    async with server:
        sess = await _dial(_port(server), them, friend=us.friend)
        for _ in range(10):  # both directions rekey several times over
            await sess.ping(timeout=10)
        clock = [fs._now()]
        monkeypatch.setattr(fs, "_now", lambda: clock[0])
        monkeypatch.setattr(pq, "REKEY_FRAMES", 10**9)
        clock[0] += pq.REKEY_SECONDS + 1
        before = sess._transport._send._key
        await sess.ping(timeout=10)
        assert sess._transport._send._key != before
        clock[0] += pq.MAX_CONNECTION_SECONDS
        with pytest.raises(fs.SessionRefused):
            await sess.send(fs.Kind.PING, bytes(8))
        await sess.close()


async def test_rekey_frames_are_refused_on_dfh1(tmp_path) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    server = await _answerer(us, friend_for=_known(them), hybrid=False)
    async with server:
        sess = await _dial(_port(server), them, hybrid=False, friend=us.friend)
        assert not sess.hybrid
        with pytest.raises(ValueError):
            await sess.send(fs.Kind.REKEY)
        await sess.close()


async def test_dfh2_to_a_house_without_it_closes_before_message_2(tmp_path) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    server = await _answerer(us, friend_for=_known(them), hybrid=False)  # a 1.5.0 house, or a failed check
    async with server:
        with pytest.raises(fs.ClosedBeforeAnswer):
            await _dial(_port(server), them, friend=us.friend)


async def test_a_complete_but_bad_message_2_is_not_a_fallback(tmp_path) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")

    async def liar(reader, writer):
        await reader.readexactly(4)
        size = struct.unpack(">H", await reader.readexactly(2))[0]
        await reader.readexactly(size)
        writer.write(fs.frame(os.urandom(fs._MSG2_SIZE_PQ)))
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(liar, "127.0.0.1", 0)
    async with server:
        with pytest.raises(fs.SessionRefused) as e:
            await _dial(_port(server), them, friend=us.friend)
        assert not isinstance(e.value, fs.ClosedBeforeAnswer)


async def test_a_flipped_ciphertext_fails_the_first_frame_without_fallback(tmp_path, monkeypatch) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    real = pq.encapsulate

    def flipped(ek):
        ss, ct = real(ek)
        return ss, bytes([ct[0] ^ 1]) + ct[1:]

    monkeypatch.setattr(pq, "encapsulate", flipped)
    server = await _answerer(us, friend_for=_known(them))
    async with server:
        sess = await _dial(_port(server), them, friend=us.friend)  # the handshake itself completes
        with pytest.raises(fs.SessionRefused) as e:
            await sess.ping(timeout=5)
        assert not isinstance(e.value, fs.ClosedBeforeAnswer)
        await sess.close()


async def test_an_invalid_encapsulation_key_closes_silently_and_the_answerer_stays_up(tmp_path, monkeypatch) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    served: list = []
    server = await _answerer(us, friend_for=_known(them), served=served)
    bad_ek = B(VECTORS["invalid_ek"][0]["ek"])
    real_generate = pq.generate
    async with server:
        monkeypatch.setattr(pq, "generate", lambda: (None, bad_ek))
        with pytest.raises(fs.ClosedBeforeAnswer):
            await _dial(_port(server), them, friend=us.friend)
        monkeypatch.setattr(pq, "generate", real_generate)
        sess = await _dial(_port(server), them, friend=us.friend)  # still answering
        await sess.ping(timeout=10)
        await sess.close()
    assert isinstance(served[0], fs.SessionRefused)


async def test_a_pinned_friend_on_dfh1_is_refused_unless_an_allowance_lasts(tmp_path) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    for pins, hybrid_house, ok in (
            ({"pq_pinned": True}, True, False),
            ({"pq_pinned": True, "classical_ok": True}, True, True),
            ({"pq_pinned": True}, False, True),   # this house can't do it: answers normally
            ({}, True, True)):
        served: list = []
        view = fs.Friend(them.keys.house_key, them.keys.session_key, **pins)

        async def friend_for(_key, view=view):
            return view

        server = await _answerer(us, friend_for=friend_for, hybrid=hybrid_house, served=served)
        async with server:
            if ok:
                sess = await _dial(_port(server), them, hybrid=False, friend=us.friend)
                await sess.ping(timeout=10)
                await sess.close()
            else:
                with pytest.raises(fs.SessionRefused):
                    await _dial(_port(server), them, hybrid=False, friend=us.friend)
                await server.counted.done()
                assert isinstance(served[0], fs.PinnedRefused)


async def test_a_v2_statement_with_another_commitment_is_refused(tmp_path) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")

    async def friend_for(_key):
        return fs.Friend(them.keys.house_key, them.keys.session_key, pq_pinned=True, classical_ok=True,
                         pq_commit=b"\x07" * 32, v2_seen=True)

    server = await _answerer(us, friend_for=friend_for)
    async with server:
        with pytest.raises(fs.SessionRefused):
            await _dial(_port(server), them, friend=us.friend)
        # The caller checks the answerer the same way.
        wrong = fs.Friend(us.keys.house_key, us.keys.session_key, pq_commit=b"\x07" * 32)
        server2 = await _answerer(us, friend_for=_known(them))
        async with server2:
            with pytest.raises(fs.SessionRefused):
                await _dial(_port(server2), them, friend=wrong)


def test_check_peer_takes_v1_from_a_v2_friend_only_on_an_allowed_dfh1_call(tmp_path) -> None:
    them = _house(tmp_path, "them")
    v2_seen = fs.Friend(them.keys.house_key, them.keys.session_key, v2_seen=True)
    with pytest.raises(fs.SessionRefused):
        fs._check_peer(them.h1, v2_seen, hybrid=False)
    allowed = fs.Friend(them.keys.house_key, them.keys.session_key, v2_seen=True, classical_ok=True)
    fs._check_peer(them.h1, allowed, hybrid=False)


# ─── the calling rules (connect.dial) ─────────────────────────────────────


def _listener_state(tmp_path, us, *, pq_ok: bool, entries: dict) -> fl.State:
    folder = tmp_path / ("listener-" + os.urandom(3).hex())
    folder.mkdir()
    (folder / fl.HELLO_FILE).write_bytes(us.h1.to_bytes())
    (folder / fl.HELLO2_FILE).write_bytes(us.h2.to_bytes())
    (folder / fl.FRIENDS_FILE).write_text(json.dumps(entries), encoding="utf-8")
    return fl.State(folder, us.keys, pq_ok=pq_ok)


def _entry(h, **pins) -> dict:
    return {h.keys.session_key.hex(): {"house": h.keys.house_key.hex(), "pending": False, **pins}}


@pytest.fixture
def seams(monkeypatch):
    log: list = []

    async def gate_caps(friend):
        return pw.encode_caps([], proto=fs.PROTO_PQ)

    async def pinned(house, how):
        log.append(("pinned", how))

    async def fell_back(house):
        log.append(("fell_back",))

    monkeypatch.setattr(fc, "GATE_CAPS", gate_caps)
    monkeypatch.setattr(fc, "PINNED", pinned)
    monkeypatch.setattr(fc, "FELL_BACK", fell_back)
    return log


def _plan(monkeypatch, them_plan, hello2):
    async def plan(_house_key):
        return them_plan

    async def hello(_me):
        return hello2

    monkeypatch.setattr(fc, "PLAN", plan)
    monkeypatch.setattr(fc, "HYBRID_HELLO", hello)


def _connector(*ports):
    calls: list[int] = []

    async def connect():
        port = ports[min(len(calls), len(ports) - 1)]
        calls.append(port)
        return await asyncio.open_connection("127.0.0.1", port)

    return connect, calls


async def _cutter():
    async def cut(reader, writer):
        writer.close()  # someone in the middle drops the DFH2 attempt

    return await asyncio.start_server(cut, "127.0.0.1", 0)


def _events(capsys) -> list[dict]:
    return [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]


async def test_dial_matrix_new_caller_to_new_answerer_pins_both_ways(tmp_path, monkeypatch, seams, capsys) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    state = _listener_state(tmp_path, us, pq_ok=True, entries=_entry(them))
    served = Served(lambda r, w: fl.handle(r, w, state))
    server = await asyncio.start_server(served, "127.0.0.1", 0)
    _plan(monkeypatch, hybrid.DialPlan(True, True, True, us.friend), them.h2)
    connect, calls = _connector(_port(server))
    async with server:
        sess = await fc.dial(connect, keys=them.keys, me=them.h1, friend=us.friend)
        assert sess.hybrid and sess.no_legacy and len(calls) == 1
        await sess.ping(timeout=10)
        await sess.close()
        await served.done(len(calls))
    assert ("pinned", "dfh2") in seams
    assert {"event": "pq_pin", "house": them.keys.house_key.hex(), "how": "dfh2"} in _events(capsys)


async def test_dial_matrix_new_caller_to_old_answerer_falls_back_through_the_gate(tmp_path, monkeypatch, seams, capsys) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    state = _listener_state(tmp_path, us, pq_ok=False, entries=_entry(them))  # an older/classical listener
    served = Served(lambda r, w: fl.handle(r, w, state))
    server = await asyncio.start_server(served, "127.0.0.1", 0)
    _plan(monkeypatch, hybrid.DialPlan(True, True, True, us.friend), them.h2)
    connect, calls = _connector(_port(server))
    async with server:
        sess = await fc.dial(connect, keys=them.keys, me=them.h1, friend=us.friend)
        assert not sess.hybrid and sess.caps_sent is not None and len(calls) == 2
        await sess.send(fs.Kind.CAPS, pw.encode_caps([]))  # a caller's own CAPS later: not sent twice
        await sess.ping(timeout=10)
        await sess.close()
        await served.done(len(calls))
    assert ("fell_back",) in seams and not any(x[0] == "pinned" for x in seams)
    caps = [e for e in _events(capsys) if e["event"] == "caps"]
    assert caps and caps[0]["proto"] == "4"


async def test_dial_never_calls_a_pinned_friend_classically_while_the_hello_is_missing(tmp_path, monkeypatch, seams) -> None:
    """R8-PQ-2: ready, but our DFH2 hello isn't written yet: a failed call,
    not a plain DFH1 call with no gate."""
    import dataclasses

    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    pinned = dataclasses.replace(us.friend, pq_pinned=True)
    _plan(monkeypatch, hybrid.DialPlan(True, False, False, pinned), None)
    connect, calls = _connector(1)
    with pytest.raises(fs.SessionRefused):
        await fc.dial(connect, keys=them.keys, me=them.h1, friend=pinned)
    assert calls == []


async def test_dial_matrix_cut_dfh2_to_a_new_answerer_fails_and_pins(tmp_path, monkeypatch, seams, capsys) -> None:
    """H1: a fallback someone induced costs a failed call, never a message
    sent classically: the answerer closes before the PONG and pins."""
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    state = _listener_state(tmp_path, us, pq_ok=True, entries=_entry(them))
    served = Served(lambda r, w: fl.handle(r, w, state))
    server = await asyncio.start_server(served, "127.0.0.1", 0)
    cutter = await _cutter()
    _plan(monkeypatch, hybrid.DialPlan(True, True, True, us.friend), them.h2)
    connect, calls = _connector(_port(cutter), _port(server))
    async with server, cutter:
        with pytest.raises(fs.SessionRefused):
            await fc.dial(connect, keys=them.keys, me=them.h1, friend=us.friend)
        await served.done()
    events = _events(capsys)
    assert {"event": "pq_pin", "house": them.keys.house_key.hex(), "how": "caps"} in events
    assert not [e for e in events if e["event"] == "caps"]  # nothing reported, no PONG
    assert len(calls) == 2


async def _no_hello2_dial(tmp_path, monkeypatch, *, pq_ok, caps_proto=None, age=0.0):
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    state = _listener_state(tmp_path, us, pq_ok=pq_ok, entries=_entry(them))
    (state.folder / fl.HELLO2_FILE).unlink()   # core hasn't written its v2 hello yet
    state.started -= age
    if caps_proto is not None:
        async def gate_caps(friend):
            return pw.encode_caps([], proto=caps_proto)
        monkeypatch.setattr(fc, "GATE_CAPS", gate_caps)
    served = Served(lambda r, w: fl.handle(r, w, state))
    server = await asyncio.start_server(served, "127.0.0.1", 0)
    _plan(monkeypatch, hybrid.DialPlan(True, True, True, us.friend), them.h2)
    connect, calls = _connector(_port(server))
    async with server:
        try:
            sess = await fc.dial(connect, keys=them.keys, me=them.h1, friend=us.friend)
            await sess.ping(timeout=10)
            await sess.close()
        except fs.SessionRefused as exc:
            sess = exc
        await served.done(len(calls))
    return sess


async def test_listener_without_hello2_closes_a_dfh2_speaking_dfh1_caller_before_the_pong(tmp_path, monkeypatch, seams, capsys) -> None:
    """R8-PQ-2(c): this house can speak DFH2 but its hello isn't written yet.
    A DFH1 call whose CAPS says 4 is closed before the PONG, no pin needed."""
    got = await _no_hello2_dial(tmp_path, monkeypatch, pq_ok=True)
    assert isinstance(got, fs.SessionRefused)
    events = _events(capsys)
    assert not [e for e in events if e["event"] in ("caps", "pq_pin")]
    # R8M-HANDSHAKES-3: the friend closed at the CAPS check, so it is not shown to be
    # older: no day-long DFH1 memory from a close that could be the network's.
    assert ("fell_back",) not in seams


async def test_listener_without_hello2_still_answers_an_older_caller(tmp_path, monkeypatch, seams, capsys) -> None:
    got = await _no_hello2_dial(tmp_path, monkeypatch, pq_ok=True, caps_proto=3)
    assert not isinstance(got, Exception) and not got.hybrid


async def test_listener_whose_pq_check_failed_still_answers_dfh1(tmp_path, monkeypatch, seams, capsys) -> None:
    got = await _no_hello2_dial(tmp_path, monkeypatch, pq_ok=False)
    assert not isinstance(got, Exception)


async def test_listener_stops_waiting_for_hello2_after_the_grace(tmp_path, monkeypatch, seams, capsys) -> None:
    got = await _no_hello2_dial(tmp_path, monkeypatch, pq_ok=True, age=fl.HELLO2_WAIT_SEC + 1)
    assert not isinstance(got, Exception)


async def test_dial_pinned_friend_never_falls_back(tmp_path, monkeypatch, seams) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    cutter = await _cutter()
    _plan(monkeypatch, hybrid.DialPlan(True, False, False, us.friend), them.h2)
    port = _port(cutter)
    connect, calls = _connector(port)
    async with cutter:
        with pytest.raises(fs.ClosedBeforeAnswer):
            await fc.dial(connect, keys=them.keys, me=them.h1, friend=us.friend)
    assert calls == [port] and not seams


async def test_dial_pinned_friend_with_an_allowance_falls_back_to_an_older_house(tmp_path, monkeypatch, seams) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    state = _listener_state(tmp_path, us, pq_ok=False, entries=_entry(them))
    served = Served(lambda r, w: fl.handle(r, w, state))
    server = await asyncio.start_server(served, "127.0.0.1", 0)
    _plan(monkeypatch, hybrid.DialPlan(True, True, True, us.friend), them.h2)
    connect, _ = _connector(_port(server))
    async with server:
        sess = await fc.dial(connect, keys=them.keys, me=them.h1, friend=us.friend)
        assert not sess.hybrid
        await sess.close()


async def test_dial_classical_house_and_legacy_friend_send_no_caps(tmp_path, monkeypatch, seams) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    state = _listener_state(tmp_path, us, pq_ok=False, entries=_entry(them))
    served = Served(lambda r, w: fl.handle(r, w, state))
    server = await asyncio.start_server(served, "127.0.0.1", 0)
    async with server:
        for plan in (hybrid.DialPlan(False, False, False, us.friend), None):
            _plan(monkeypatch, plan, None)
            connect, calls = _connector(_port(server))
            sess = await fc.dial(connect, keys=them.keys, me=them.h1, friend=us.friend)
            assert sess.caps_sent is None and not sess.no_legacy and len(calls) == 1
            await sess.close()


async def test_listener_refuses_a_pinned_friend_on_dfh1_and_tells_core(tmp_path, capsys) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    state = _listener_state(tmp_path, us, pq_ok=True, entries=_entry(them, pq=True))
    served = Served(lambda r, w: fl.handle(r, w, state))
    server = await asyncio.start_server(served, "127.0.0.1", 0)
    async with server:
        with pytest.raises(fs.SessionRefused):
            await _dial(_port(server), them, hybrid=False, friend=us.friend)
        await served.done()
        assert {"event": "pq_refused", "house": them.keys.house_key.hex()} in _events(capsys)
        # An admin's allowance (until a time ahead) lets it through.
        future = (datetime.now(timezone.utc) + timedelta(days=1)).timestamp()
        (state.folder / fl.FRIENDS_FILE).write_text(json.dumps(_entry(them, pq=True, classical_until=future)))
        os.utime(state.folder / fl.FRIENDS_FILE, ns=(0, os.stat(state.folder / fl.FRIENDS_FILE).st_mtime_ns + 10**6))
        sess = await _dial(_port(server), them, hybrid=False, friend=us.friend)
        await sess.ping(timeout=10)
        await sess.close()


async def test_a_pin_core_missed_is_told_again_a_minute_on_and_hourly_once_pinned(tmp_path, capsys) -> None:
    """Security, cycle 160: the hourly pin event waited an hour even when the
    friend list still showed the friend unpinned."""
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    state = _listener_state(tmp_path, us, pq_ok=True, entries=_entry(them))
    served = Served(lambda r, w: fl.handle(r, w, state))
    server = await asyncio.start_server(served, "127.0.0.1", 0)

    made = 0

    async def call() -> int:
        nonlocal made
        made += 1
        sess = await _dial(_port(server), them, hybrid=True, friend=us.friend)
        await sess.ping(timeout=10)
        await sess.close()
        await served.done(made)
        return len([e for e in _events(capsys) if e["event"] == "pq_pin"])

    def age(sec: float) -> None:
        state._pinned_told[them.keys.house_key] -= sec

    async with server:
        assert await call() == 1
        assert await call() == 0                           # within the minute
        age(fl.PIN_TOLD_UNPINNED_SEC + 1)
        assert await call() == 1                           # core missed it: told again
        (state.folder / fl.FRIENDS_FILE).write_text(json.dumps(_entry(them, pq=True)))
        os.utime(state.folder / fl.FRIENDS_FILE, ns=(0, os.stat(state.folder / fl.FRIENDS_FILE).st_mtime_ns + 10**6))
        age(fl.PIN_TOLD_UNPINNED_SEC + 1)
        assert await call() == 0                           # pinned now: hourly
        age(fl.PIN_TOLD_PINNED_SEC)
        assert await call() == 1


def test_listener_reads_broken_pins_as_pinned() -> None:
    assert fl._read_pq({"pq": "yes"}) == (True, 0.0, None, True)
    assert fl._read_pq({"commit": "zz"}) == (True, 0.0, None, True)
    assert fl._read_pq({}) == (False, 0.0, None, False)


def test_listener_invites_carry_versions(tmp_path) -> None:
    path = tmp_path / "invites.json"
    path.write_text(json.dumps({"a" * 32: 5.0, "b" * 32: {"expires": 6.0, "version": 3},
                                "c" * 32: {"expires": 6.0, "version": 9}}))
    got = fl._read_invites(path)
    assert got == {B("a" * 32): (5.0, 2), B("b" * 32): (6.0, 3)}


async def test_an_upgraded_session_never_learns_legacy_from_a_close() -> None:
    class Closing:
        peer_house_key = b"\x01" * 32
        peer = SimpleNamespace(statement=None, epoch=b"\x00" * 8)
        no_legacy = True

        async def send(self, kind, body=b""):
            return None

        async def recv(self, **_):
            raise fs.SessionRefused("closed")

    async def saw(*_):
        return None

    sess = Closing()
    assert await pw.offer(sess, b"x", saw=saw, deadline=1, known=pw.Known()) is pw.Offer.NO_ANSWER
    sess.no_legacy = False
    assert await pw.offer(sess, b"x", saw=saw, deadline=1, known=pw.Known()) is pw.Offer.LEGACY


def test_caps_says_4_only_when_the_house_speaks_dfh2(monkeypatch) -> None:
    monkeypatch.setitem(fs.HOUSE, "pq", False)
    assert pw.parse_caps(pw.encode_caps([])).proto == 3
    monkeypatch.setitem(fs.HOUSE, "pq", True)
    assert pw.parse_caps(pw.encode_caps([])).proto == 4


# ─── the rules as pure functions ──────────────────────────────────────────


def _fpq(**over) -> hybrid.FriendPQ:
    base = dict(id="f1", house_key=b"\x01" * 32, session_key=b"\x02" * 32, pq_since=None, pq_commit=None,
                statement_version=1, pq_problem=None, dfh1_at=None, classical_from=None, classical_until=None,
                classical_by=None, peer_proto=None, statement_at=1)
    base.update(over)
    return hybrid.FriendPQ(**base)


NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


def _r(p):
    return (p.hybrid_first, p.fallback, p.gate)


def test_dial_plans() -> None:
    plan = hybrid.plan_for
    assert plan(None, ready=True) is None
    assert _r(plan(_fpq(), ready=False, now=NOW)) == (False, False, False)
    assert _r(plan(_fpq(), ready=True, now=NOW)) == (True, True, True)
    pinned = _fpq(pq_since=NOW)
    assert _r(plan(pinned, ready=True, now=NOW)) == (True, False, False)
    allowed = _fpq(pq_since=NOW, classical_from=NOW, classical_until=NOW + timedelta(days=7))
    assert _r(plan(allowed, ready=True, now=NOW)) == (True, True, True)
    lapsed = _fpq(pq_since=NOW, classical_from=NOW, classical_until=NOW - timedelta(seconds=1))
    assert _r(plan(lapsed, ready=True, now=NOW)) == (True, False, False)
    recent = _fpq(dfh1_at=NOW - timedelta(hours=1))
    assert _r(plan(recent, ready=True, now=NOW)) == (False, True, True)
    day_old = _fpq(dfh1_at=NOW - timedelta(hours=25))
    assert _r(plan(day_old, ready=True, now=NOW)) == (True, True, True)
    legacy = _fpq(peer_proto=1)
    assert _r(plan(legacy, ready=True, now=NOW)) == (True, True, False)
    assert plan(pinned, ready=True, now=NOW).friend.pq_pinned


def test_statement_rules(tmp_path) -> None:
    them = _house(tmp_path, "them")
    v1, v2 = them.h1.statement, them.h2.statement
    assert hybrid.statement_rule(_fpq(), v1) == "take"
    assert hybrid.statement_rule(_fpq(statement_version=2), v1) == "refuse"
    assert hybrid.statement_rule(_fpq(statement_version=2, pq_commit=v2.pq_commit), v2) == "take"
    assert hybrid.statement_rule(_fpq(statement_version=2, pq_commit=b"\x09" * 32), v2) == "key_changed"
    # During an allowance too: the allowance never touches the commitment.
    during = _fpq(statement_version=2, pq_commit=b"\x09" * 32, pq_since=NOW, classical_from=NOW,
                  classical_until=NOW + timedelta(days=1))
    assert hybrid.statement_rule(during, v2) == "key_changed"
    assert hybrid.new_friend_columns(v2) == {"statement_version": 2, "pq_commit": v2.pq_commit, "pinned": True}
    assert hybrid.new_friend_columns(v1)["pinned"] is False


def test_cards_and_words() -> None:
    assert hybrid.card(_fpq(), ready=True, now=NOW) is None  # not upgraded: nothing at all
    assert hybrid.card(_fpq(pq_since=NOW), ready=False, now=NOW) is None
    assert hybrid.card(_fpq(pq_since=NOW), ready=True, now=NOW)["label"] == pq_labels.PROTECTED_LABEL
    went = hybrid.card(_fpq(pq_since=NOW, pq_problem="went_back"), ready=True, now=NOW)
    assert went["state"] == "went_back" and went["action"] == pq_labels.ALLOW_BUTTON
    over = hybrid.card(_fpq(pq_since=NOW, pq_problem="went_back", classical_from=NOW,
                            classical_until=NOW + timedelta(days=7), classical_by="admin"), ready=True, now=NOW)
    assert over["state"] == "override" and over["label"] == pq_labels.OVERRIDE_LABEL
    assert "3 December 2026" in over["text"] and "10 December 2026" in over["text"]
    changed = hybrid.card(_fpq(pq_since=NOW, pq_problem="key_changed", classical_from=NOW,
                               classical_until=NOW + timedelta(days=7)), ready=True, now=NOW)
    assert changed["state"] == "key_changed" and changed["action"] is None
    assert pq_labels.PROTECTED_LABEL == "Future-proof"
    assert pq_labels.OVERRIDE_LABEL == "Future-proof protection off"


def test_no_label_or_button_says_quantum() -> None:
    for name in dir(pq_labels):
        value = getattr(pq_labels, name)
        if name.isupper() and isinstance(value, str) and not name.startswith("EXPLAINER"):
            assert "quantum" not in value.lower(), name


def test_friend_list_file_carries_the_pins(tmp_path, monkeypatch) -> None:
    from domovoi.friend_houses import service

    monkeypatch.setattr(service, "_listener_folder", lambda: tmp_path / "l")
    peer = service._Peer("f1", b"\x00" * 32, None, None, b"\x02" * 32, b"\x01" * 32, False)
    pins = {b"\x02" * 32: _fpq(pq_since=NOW, statement_version=2, pq_commit=b"\x05" * 32,
                               classical_from=NOW, classical_until=datetime.now(timezone.utc) + timedelta(days=1))}
    folder = service._write_friend_list([peer], pins)
    entry = json.loads((folder / fl.FRIENDS_FILE).read_text())[(b"\x02" * 32).hex()]
    assert entry["pq"] is True and entry["v2"] is True and entry["commit"] == "05" * 32
    assert entry["classical_until"] > 0
    got = fl._read_friends(folder / fl.FRIENDS_FILE)[b"\x02" * 32]
    assert got.view(datetime.now(timezone.utc).timestamp()).classical_ok


async def test_unreadable_pins_at_the_first_write_fail_closed(tmp_path, monkeypatch) -> None:
    """R8-PQ-3: no pins read yet since the core started and the read fails:
    every friend is written as pinned, never as not pinned. A later good
    read is kept when a following read fails."""
    import contextlib

    from domovoi.db import session as dbs
    from domovoi.friend_houses import plugin_mail, service

    monkeypatch.setattr(service, "_listener_folder", lambda: tmp_path / "l")
    peer = service._Peer("f1", b"\x00" * 32, None, None, b"\x02" * 32, b"\x01" * 32, False)
    state = {"fail": True}

    async def inputs():
        return [peer], {}

    async def nothing(*a, **k):
        return None

    async def apps(_s):
        return {}

    async def all_pins(_s):
        if state["fail"]:
            raise RuntimeError("database error")
        return {b"\x02" * 32: _fpq()}  # a good read lists every active friend, pinned or not

    @contextlib.asynccontextmanager
    async def scope():
        yield object()

    monkeypatch.setattr(service, "_inputs", inputs)
    monkeypatch.setattr(service, "_write_phones", nothing)
    monkeypatch.setattr(service, "_write_invites", lambda *a, **k: None)
    monkeypatch.setattr(service, "_LAST_PINS", {"pins": None, "versions": {}})
    monkeypatch.setattr(dbs, "session_scope", scope)
    monkeypatch.setattr(plugin_mail, "listener_apps", apps)
    monkeypatch.setattr(hybrid, "expire_allowances", nothing)
    monkeypatch.setattr(hybrid, "all_friends_pq", all_pins)
    key = (b"\x02" * 32).hex()
    path = tmp_path / "l" / fl.FRIENDS_FILE
    await service.write_listener_files()
    entry = json.loads(path.read_text())[key]
    assert entry["pq"] is True and entry["v2"] is True
    state["fail"] = False
    await service.write_listener_files()   # a good read: no pins, so unpinned
    assert not json.loads(path.read_text())[key].get("pq")
    state["fail"] = True
    await service.write_listener_files()   # a failure now keeps the last good read
    assert not json.loads(path.read_text())[key].get("pq")
    # R8M-HANDSHAKES-6: a friend made since that read has no remembered pins
    # and is written pinned, not open; an open invite keeps the version it had.
    other = service._Peer("f2", b"\x03" * 32, None, None, b"\x04" * 32, b"\x05" * 32, False)
    peers = [peer, other]

    async def inputs2():
        return peers, {}

    monkeypatch.setattr(service, "_inputs", inputs2)
    await service.write_listener_files()   # a failure, with a newer friend
    doc = json.loads(path.read_text())
    assert not doc[key].get("pq")
    assert doc[(b"\x04" * 32).hex()]["pq"] is True and doc[(b"\x04" * 32).hex()]["v2"] is True


async def test_unreadable_invite_versions_are_never_read_as_classical(tmp_path, monkeypatch) -> None:
    """R8M-HANDSHAKES-6: a failed read keeps the last good versions, and a file
    made since is a v3 file when the house speaks it."""
    import contextlib

    from domovoi.db import session as dbs
    from domovoi.friend_houses import plugin_mail, service

    monkeypatch.setattr(service, "_listener_folder", lambda: tmp_path / "l")
    written: list = []
    state = {"fail": False}

    async def inputs():
        return [], {"old": 1.0, "new": 2.0}

    async def nothing(*a, **k):
        return None

    async def apps(_s):
        return {}

    async def all_pins(_s):
        if state["fail"]:
            raise RuntimeError("database error")
        return {}

    class _Scope:
        async def execute(self, *_a, **_k):
            return [("old", 3)]

    @contextlib.asynccontextmanager
    async def scope():
        yield _Scope()

    monkeypatch.setattr(service, "_inputs", inputs)
    monkeypatch.setattr(service, "_write_phones", nothing)
    monkeypatch.setattr(service, "_write_invites", lambda invites, versions=None, tries=None: written.append(dict(versions)))
    monkeypatch.setattr(service, "_LAST_PINS", {"pins": None, "versions": {}})
    monkeypatch.setattr(service, "pq_ready", lambda: True)
    monkeypatch.setattr(dbs, "session_scope", scope)
    monkeypatch.setattr(plugin_mail, "listener_apps", apps)
    monkeypatch.setattr(hybrid, "expire_allowances", nothing)
    monkeypatch.setattr(hybrid, "all_friends_pq", all_pins)
    await service.write_listener_files()
    assert written[-1] == {"old": 3}
    state["fail"] = True
    await service.write_listener_files()
    assert written[-1] == {"old": 3, "new": 3}   # the old one as it was; the new one as a v3 file


async def test_a_request_on_another_pairing_than_its_file_is_dropped(monkeypatch) -> None:
    """R8M-HANDSHAKES-6: the core compares the pairing the listener used with
    the version of the friend file the request came on."""
    import contextlib

    from domovoi.db import session as dbs
    from domovoi.friend_houses import friending, service, store

    got: list = []

    async def on_event(event):
        got.append(event)

    async def invite(_s, _id):
        return {"version": 3}

    @contextlib.asynccontextmanager
    async def scope():
        yield object()

    monkeypatch.setattr(friending, "on_event", on_event)
    monkeypatch.setattr(store, "invite", invite)
    monkeypatch.setattr(dbs, "session_scope", scope)
    await service._request_event({"event": "request", "invite": "ab", "pairing": "2"})
    assert got == []
    await service._request_event({"event": "request", "invite": "ab", "pairing": "3"})
    assert len(got) == 1


# ─── pairing v3 ───────────────────────────────────────────────────────────


async def _pair(tmp_path, *, file_version: int, invite_version: int, hybrid_answer: bool, asker_v2: bool = True):
    a, b = _house(tmp_path, "inviter"), _house(tmp_path, "asker")
    invite_id = os.urandom(16)
    f = ff.parse(ff.make(a.keys, pairing_onion=bytes(32), invite_id=invite_id, expires_day=99999,
                         name="A", version=file_version).to_text())
    results: list = []

    async def handle(reader, writer):
        async def invite_open(_):
            return True
        try:
            results.append(await fp.answer(reader, writer, keys=a.keys, invite_open=invite_open,
                                           hybrid=hybrid_answer, invite_version=lambda _i: invite_version))
        except fp.PairingRefused as e:
            results.append(e)
        finally:
            writer.close()

    counted = Served(handle)
    server = await asyncio.start_server(counted, "127.0.0.1", 0)
    async with server:
        r, w = await asyncio.open_connection("127.0.0.1", _port(server))
        try:
            code = await fp.ask(r, w, file=f, keys=b.keys, statement=(b.h2 if asker_v2 else b.h1).statement,
                                reach_private=b"\x03" * 32, name="B")
        except fp.PairingRefused as e:
            code = e
        await counted.done()
    return code, results


async def test_pairing_v3_round_trip(tmp_path) -> None:
    code, results = await _pair(tmp_path, file_version=3, invite_version=3, hybrid_answer=True)
    assert isinstance(code, str) and results[0].code == code and results[0].version == 3
    assert results[0].statement.version == 2 and results[0].statement.hybrid


async def test_pairing_v2_still_works_on_an_upgraded_house(tmp_path) -> None:
    code, results = await _pair(tmp_path, file_version=2, invite_version=2, hybrid_answer=True, asker_v2=False)
    assert isinstance(code, str) and results[0].version == 2


@pytest.mark.parametrize("file_version,invite_version,hybrid_answer", [
    (3, 2, True),    # a v3 call on a v2 invite
    (2, 3, True),    # a v2 call on a v3 invite: no downgrade of a v3 file
    (3, 3, False),   # the house's check failed: DFP3 isn't answered
])
async def test_pairing_versions_never_mix(tmp_path, file_version, invite_version, hybrid_answer) -> None:
    code, results = await _pair(tmp_path, file_version=file_version, invite_version=invite_version,
                                hybrid_answer=hybrid_answer, asker_v2=file_version == 3)
    assert isinstance(code, fp.PairingRefused) and isinstance(results[0], fp.PairingRefused)


def test_pairing_code_v4_vector() -> None:
    v = VECTORS["pairing_code_v4"]
    assert fp.code(B(v["h_pq"]), B(v["inviter_house"]), B(v["asker_house"]), B(v["n_inviter"]),
                   B(v["n_asker"]), v3=True) == v["code"]
    assert fp.code(B(v["h_pq"]), B(v["inviter_house"]), B(v["asker_house"]), B(v["n_inviter"]),
                   B(v["n_asker"])) != v["code"]


def test_friend_file_v3(tmp_path) -> None:
    a = _house(tmp_path, "a")
    f = ff.make(a.keys, pairing_onion=bytes(32), invite_id=b"\x01" * 16, expires_day=1, name="A", version=3)
    assert ff.parse(f.to_text()).version == 3
    assert ff.parse(ff.make(a.keys, pairing_onion=bytes(32), invite_id=b"\x01" * 16, expires_day=1,
                            name="A").to_text()).version == 2
    with pytest.raises(ValueError):
        ff.make(a.keys, pairing_onion=bytes(32), invite_id=b"\x01" * 16, expires_day=1, name="A", version=4)


# ─── away chat: DAC2 ──────────────────────────────────────────────────────


def _away_state(tmp_path, house_key, phone_pub, *, pq_ok=True, pq_house=True, pinned=(),
                pq_wait=False) -> al.AwayState:
    folder = tmp_path / ("away-" + os.urandom(3).hex())
    folder.mkdir()
    (folder / al.PHONES_FILE).write_text(json.dumps({
        "on": True, "phones": {phone_pub.hex(): "dev1"}, "pq_house": pq_house,
        "pq": [p.hex() for p in pinned], **({"pq_wait": True} if pq_wait else {})}))
    events: list = []
    state = al.AwayState(folder, house_key, emit=lambda ev, **kw: events.append({"event": ev, **kw}))
    state.pq_ok = pq_ok
    state.events = events  # type: ignore[attr-defined]
    return state


async def _phone(port, house_pub, phone_key, *, hybrid: bool, version: str = "1.0.0", platform: int = 1):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    hs = Handshake("IK", initiator=True, prologue=wire.PROLOGUE_PQ if hybrid else wire.PROLOGUE,
                   static=phone_key, remote_static=house_pub)
    if hybrid:
        private, ek = pq.generate()
        payload = wire.encode_phone_hello(platform, version, proto=wire.PROTO_PQ) + bytes([pq.PQ_VERSION]) + ek
        w.write(wire.PREFACE_PQ + wire.frame(hs.write_message(payload)))
    else:
        w.write(wire.PREFACE + wire.frame(hs.write_message(wire.encode_phone_hello(platform, version))))
    await w.drain()
    try:
        size = struct.unpack(">H", await asyncio.wait_for(r.readexactly(2), 5))[0]
    except asyncio.IncompleteReadError:
        w.close()
        return None
    answer = hs.read_message(await r.readexactly(size))
    if hybrid:
        assert wire.parse_house_hello(answer[:6]) == (wire.PROTO_PQ, wire.MAX_PICTURE)
        ct = answer[6:]
        t = hs.hybrid_transport(pq.decapsulate(private, ct), ek, ct, pq.LABEL_AWAY)
    else:
        assert wire.parse_house_hello(answer) == (wire.PROTO, wire.MAX_PICTURE)
        t = hs.transport()
    return SimpleNamespace(r=r, w=w, t=t)


async def _ping(phone) -> int:
    phone.w.write(wire.frame(phone.t.encrypt(wire.encode_message(wire.PING, 0))))
    await phone.w.drain()
    while True:
        size = struct.unpack(">H", await asyncio.wait_for(phone.r.readexactly(2), 5))[0]
        plain = phone.t.decrypt(await phone.r.readexactly(size))
        if plain[0] == wire.HOUSE_REKEY:
            phone.t.rekey_recv()
            continue
        return plain[0]


async def test_dac2_round_trip_pins_the_phone_and_rekeys(tmp_path, monkeypatch) -> None:
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    state = _away_state(tmp_path, house, fid.public_bytes(phone_key))
    monkeypatch.setattr(pq, "REKEY_FRAMES", 2)
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    async with server:
        phone = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True)
        assert phone.t.hybrid
        for n in range(6):
            assert await _ping(phone) == wire.PONG
            if n == 2:  # the phone rekeys its own direction too
                phone.w.write(wire.frame(phone.t.encrypt(wire.encode_message(wire.REKEY, 0))))
                phone.t.rekey_send()
        phone.w.close()
    assert {"event": "away_pq_pin", "device": "dev1", "noise": fid.public_bytes(phone_key).hex(),
            "how": "dac2"} in state.events


async def _closed(phone) -> bool:
    """Whether the house closes the connection (reading until the end)."""
    try:
        while True:
            head = await asyncio.wait_for(phone.r.readexactly(2), 5)
            await phone.r.readexactly(struct.unpack(">H", head)[0])
    except asyncio.IncompleteReadError:
        return True


async def test_a_rekey_before_it_is_due_closes_the_connection(tmp_path, monkeypatch) -> None:
    """R8-DAC2-4: the wire note says a rekey is due after 65,536 frames or
    10 minutes; the house closes on one sooner, and takes one when due."""
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    state = _away_state(tmp_path, house, fid.public_bytes(phone_key))
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    async with server:
        early = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True)
        assert await _ping(early) == wire.PONG
        early.w.write(wire.frame(early.t.encrypt(wire.encode_message(wire.REKEY, 0))))
        assert await _closed(early)
        # Due by frames:
        monkeypatch.setattr(pq, "REKEY_FRAMES", 3)
        by_frames = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True)
        for _ in range(3):
            assert await _ping(by_frames) == wire.PONG
        by_frames.w.write(wire.frame(by_frames.t.encrypt(wire.encode_message(wire.REKEY, 0))))
        by_frames.t.rekey_send()
        assert await _ping(by_frames) == wire.PONG
        # ...and a second one at once is early again.
        by_frames.w.write(wire.frame(by_frames.t.encrypt(wire.encode_message(wire.REKEY, 0))))
        assert await _closed(by_frames)
        # Due by time:
        monkeypatch.setattr(pq, "REKEY_FRAMES", 10**9)
        by_time = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True)
        assert await _ping(by_time) == wire.PONG
        for conn in state.conns.values():
            conn.rekeyed_recv_at -= pq.REKEY_SECONDS
        by_time.w.write(wire.frame(by_time.t.encrypt(wire.encode_message(wire.REKEY, 0))))
        by_time.t.rekey_send()
        assert await _ping(by_time) == wire.PONG
        by_time.w.close()


async def test_a_hybrid_connection_past_24_hours_is_closed_by_the_house(tmp_path) -> None:
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    state = _away_state(tmp_path, house, fid.public_bytes(phone_key))
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    async with server:
        old = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True)
        assert await _ping(old) == wire.PONG
        young = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True)
        assert await _ping(young) == wire.PONG
        first = min(state.conns.values(), key=lambda c: c.id)
        first.opened_at -= pq.MAX_CONNECTION_SECONDS + 1
        state.watch_once()
        assert await _closed(old)
        assert await _ping(young) == wire.PONG  # the other one stays
        # The check on a frame, not only on the watch:
        for conn in state.conns.values():
            conn.opened_at -= pq.MAX_CONNECTION_SECONDS + 1
        young.w.write(wire.frame(young.t.encrypt(wire.encode_message(wire.PING, 0))))
        assert await _closed(young)


async def test_dac2_is_refused_while_the_house_does_not_speak_it(tmp_path) -> None:
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    for pq_ok, pq_house in ((False, True), (True, False)):
        state = _away_state(tmp_path, house, fid.public_bytes(phone_key), pq_ok=pq_ok, pq_house=pq_house)
        server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
        async with server:
            assert await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True) is None
            phone = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False)
            assert await _ping(phone) == wire.PONG  # DAC1 as before
            phone.w.close()


async def test_a_house_not_ready_yet_closes_a_classical_hello_that_must_not_get_one(tmp_path, monkeypatch) -> None:
    """R8-DAC2-1: while the house can speak DAC2 but is merely not ready, a
    pinned phone and an app at or above the floor get a close (and dial
    again), not a classical answer; an older app is still answered."""
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    pub = fid.public_bytes(phone_key)
    monkeypatch.setitem(wire.DAC2_FIRST_VERSION, "android", "1.6.0")
    state = _away_state(tmp_path, house, pub, pq_house=False, pq_wait=True, pinned=[pub])
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    async with server:
        assert await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False) is None  # pinned
        assert await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True) is None
    state = _away_state(tmp_path, house, pub, pq_house=False, pq_wait=True)
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    async with server:
        assert await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False,
                            version="1.6.0") is None
        older = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False, version="1.5.0")
        assert await _ping(older) == wire.PONG
        older.w.close()
    assert not [e for e in state.events if e["event"] == "away_pq_pin"]  # closed, not pinned


async def test_a_house_that_failed_for_good_answers_classically(tmp_path, monkeypatch) -> None:
    """The other two states: this listener's own check failed, or core
    says nothing is pending (or the wait is over): classical, as the phone's
    card then says."""
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    pub = fid.public_bytes(phone_key)
    monkeypatch.setitem(wire.DAC2_FIRST_VERSION, "android", "1.6.0")
    for kw, aged in (({"pq_ok": False, "pq_wait": True}, False), ({"pq_wait": False}, False),
                     ({"pq_wait": True}, True)):
        state = _away_state(tmp_path, house, pub, pq_house=False, pinned=[pub], **kw)
        if aged:
            state.started -= al.PQ_WAIT_SEC + 1
        server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
        async with server:
            p1 = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False, version="1.6.0")
            assert await _ping(p1) == wire.PONG
            p1.w.close()


async def test_a_ready_house_still_refuses_as_before(tmp_path) -> None:
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    pub = fid.public_bytes(phone_key)
    state = _away_state(tmp_path, house, pub, pq_wait=True, pinned=[pub])  # ready wins over the wait flag
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    async with server:
        assert await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False) is None
        phone = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True)
        assert await _ping(phone) == wire.PONG
        phone.w.close()


def test_away_pq_pending_tells_not_ready_yet_from_failed_for_good(monkeypatch) -> None:
    from types import SimpleNamespace as NS

    from domovoi.friend_houses import hybrid
    from domovoi.friend_houses import service as svc

    monkeypatch.setattr(svc, "sys", NS(platform="linux"))
    monkeypatch.setattr(svc, "_PROCESS_STARTED", svc.time.monotonic())
    monkeypatch.setattr(hybrid, "_HOUSE", {"core": None, "listener": None, "key_problem": None})
    monkeypatch.setattr(svc, "_AWAY_PQ", {"commitment": None, "missing": False, "done": False})
    assert svc.away_pq_pending() is True  # checks not in yet
    hybrid._HOUSE.update(core=True, listener=True)
    assert svc.away_pq_pending() is True  # commitment not made yet
    svc._AWAY_PQ.update(commitment="c", done=True)
    assert svc.away_pq_pending() is False  # ready
    svc._AWAY_PQ.update(commitment=None, missing=True)
    assert svc.away_pq_pending() is False  # key missing: for good
    svc._AWAY_PQ.update(commitment=None, done=False)
    hybrid._HOUSE.update(core=False)
    assert svc.away_pq_pending() is False  # core's check failed
    hybrid._HOUSE.update(core=True, listener=False)
    assert svc.away_pq_pending() is False  # listener's check failed
    hybrid._HOUSE.update(listener=None)
    monkeypatch.setattr(svc, "_PROCESS_STARTED", svc.time.monotonic() - al.PQ_WAIT_SEC - 1)
    assert svc.away_pq_pending() is False  # waited long enough


def _away_world(monkeypatch, *, core=True, listener=None, commitment="c", key_problem=None, since=None,
                started_ago=0.0, proc=None):
    from types import SimpleNamespace as NS

    from domovoi.friend_houses import service as svc

    monkeypatch.setattr(svc, "sys", NS(platform="linux"))
    monkeypatch.setattr(svc, "_PROCESS_STARTED", svc.time.monotonic() - started_ago)
    monkeypatch.setattr(hybrid, "_HOUSE", {"core": core, "listener": listener, "key_problem": key_problem})
    monkeypatch.setattr(svc, "_AWAY_PQ", {"commitment": commitment, "missing": False,
                                          "done": commitment is not None, "since": since})
    monkeypatch.setitem(svc._LISTENER, "proc", proc)
    return svc


async def test_the_away_listener_follows_away_readiness_not_friend_houses_key(monkeypatch, tmp_path) -> None:
    """R8M-HANDSHAKES-1: with a Friend Houses key problem the house is not
    ready for friends, but away chat is, and phones.json says so."""
    svc = _away_world(monkeypatch, key_problem="missing", since=0.0, started_ago=10_000.0)
    svc._AWAY_PQ["since"] = svc.time.monotonic()
    files: list = []
    changed: list = []
    monkeypatch.setattr(svc, "listener_files_soon", lambda **k: files.append(k))
    monkeypatch.setattr(svc, "_pq_changed", lambda: changed.append(1))
    svc._listener_checked(True)            # its check passed: away is ready, Friend Houses is not
    assert svc.away_pq_ready() and not svc.pq_ready()
    assert files == [{}] and not changed   # the files are written again anyway
    files.clear()
    svc._listener_checked(None)            # the listener restarted: waiting, not ready
    assert files and not changed
    files.clear()
    svc._listener_checked(False)           # its check failed for good: pending ends, rewritten
    assert files and not svc.away_pq_pending()

    async def inputs():
        return True, [NS(noise_pub=b"\x01" * 32, device_id="android-1", pq=False)]

    monkeypatch.setattr(svc, "_away_inputs", inputs)
    svc._listener_checked(None)
    svc._listener_checked(True)
    await svc._write_phones(tmp_path)
    doc = json.loads((tmp_path / al.PHONES_FILE).read_text())
    assert doc["pq_house"] is True and "pq_wait" not in doc


def test_the_house_still_tells_friend_houses_readiness_changes(monkeypatch) -> None:
    svc = _away_world(monkeypatch, listener=None, since=None)
    changed: list = []
    monkeypatch.setattr(svc, "_pq_changed", lambda: changed.append(1))
    monkeypatch.setattr(svc, "listener_files_soon", lambda **k: None)
    svc._listener_checked(True)   # nothing in the way: Friend Houses is ready too
    assert changed == [1]


async def test_the_away_watch_rewrites_a_phones_file_that_disagrees(monkeypatch) -> None:
    """R8M-HANDSHAKES-1: a rewrite that failed (or a check that came in
    meanwhile) is noticed by the away watch within one pass."""
    svc = _away_world(monkeypatch, listener=True, since=None)
    files: list = []
    monkeypatch.setattr(svc, "listener_files_soon", lambda **k: files.append(k))
    monkeypatch.setattr(svc, "AWAY_WATCH_SEC", 0.0)
    passes = {"n": 0}

    async def inputs():
        passes["n"] += 1
        if passes["n"] > 1:
            raise asyncio.CancelledError
        return True, []

    monkeypatch.setattr(svc, "_away_inputs", inputs)
    monkeypatch.setitem(svc._AWAY, "phones", svc._away_fingerprint(True, []))
    monkeypatch.setitem(svc._AWAY, "pq_written", (False, True))  # the file says "not ready, pending"
    with pytest.raises(asyncio.CancelledError):
        await svc._away_watch()
    assert files == [{}]


def test_pending_counts_from_the_listeners_own_start_not_the_cores(monkeypatch) -> None:
    """R8M-HANDSHAKES-2: a listener restarted long after the core started is
    waited for too, and a listener that has waited long enough is not."""
    svc = _away_world(monkeypatch, listener=None, since=None, started_ago=al.PQ_WAIT_SEC * 5, proc=object())
    assert svc.away_pq_pending() is False          # no listener start seen: the core's clock is old
    svc._AWAY_PQ["since"] = svc.time.monotonic()   # the listener just (re)started
    assert svc.away_pq_pending() is True
    svc._AWAY_PQ["since"] = svc.time.monotonic() - al.PQ_WAIT_SEC - 1
    assert svc.away_pq_pending() is False
    hybrid._HOUSE.update(listener=False)           # failed for good: never pending
    svc._AWAY_PQ["since"] = svc.time.monotonic()
    assert svc.away_pq_pending() is False


async def test_phones_file_says_wait_after_a_late_listener_restart(monkeypatch, tmp_path) -> None:
    svc = _away_world(monkeypatch, listener=None, since=None, started_ago=al.PQ_WAIT_SEC * 5, proc=object())
    svc._AWAY_PQ["since"] = svc.time.monotonic()

    async def inputs():
        return True, [NS(noise_pub=b"\x01" * 32, device_id="android-1", pq=True)]

    monkeypatch.setattr(svc, "_away_inputs", inputs)
    await svc._write_phones(tmp_path)
    doc = json.loads((tmp_path / al.PHONES_FILE).read_text())
    assert doc["pq_wait"] is True and doc["pq"] == [(b"\x01" * 32).hex()] and not doc.get("pq_house")


def test_idle_is_pending_without_a_clock_before_the_first_phone(monkeypatch) -> None:
    """R8M-HANDSHAKES-5: no phone, so no listener: the house will speak DAC2
    when one starts (core passed, commitment made), however old the core is."""
    svc = _away_world(monkeypatch, listener=None, since=None, started_ago=al.PQ_WAIT_SEC * 5, proc=None)
    assert svc.away_pq_idle() is True and svc.away_pq_pending() is True
    svc._LISTENER["proc"] = object()               # a listener started: the clock counts from its start
    assert svc.away_pq_idle() is False and svc.away_pq_pending() is False
    svc._LISTENER["proc"] = None
    svc._AWAY_PQ.update(commitment=None, done=True)  # no key: for good
    assert svc.away_pq_idle() is False and svc.away_pq_pending() is False
    svc._AWAY_PQ.update(commitment="c")
    hybrid._HOUSE.update(core=False)
    assert svc.away_pq_idle() is False and svc.away_pq_pending() is False


async def test_the_state_route_says_idle(monkeypatch) -> None:
    from domovoi.away import routes

    _away_world(monkeypatch, listener=None, since=None, proc=None)
    assert (await routes.away_state(None))["pq_idle"] is True


async def test_dac1_from_a_pinned_phone_is_refused(tmp_path) -> None:
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    state = _away_state(tmp_path, house, fid.public_bytes(phone_key), pinned=[fid.public_bytes(phone_key)])
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    async with server:
        assert await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False) is None


async def test_dac1_from_an_app_version_that_speaks_dac2_pins_and_closes(tmp_path, monkeypatch) -> None:
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    monkeypatch.setitem(wire.DAC2_FIRST_VERSION, "android", "1.6.0")
    state = _away_state(tmp_path, house, fid.public_bytes(phone_key))
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    async with server:
        assert await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False,
                            version="1.6.0-beta.1") is None
        older = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=False, version="1.5.0")
        assert await _ping(older) == wire.PONG
        older.w.close()
    assert [e["how"] for e in state.events if e["event"] == "away_pq_pin"] == ["version"]


async def test_dac2_with_an_invalid_key_closes_silently(tmp_path, monkeypatch) -> None:
    house, phone_key = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    state = _away_state(tmp_path, house, fid.public_bytes(phone_key))
    server = await asyncio.start_server(state.handle, "127.0.0.1", 0)
    bad = B(VECTORS["invalid_ek"][1]["ek"])
    real = pq.generate
    async with server:
        monkeypatch.setattr(pq, "generate", lambda: (None, bad))
        assert await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True) is None
        monkeypatch.setattr(pq, "generate", real)
        phone = await _phone(_port(server), fid.public_bytes(house), phone_key, hybrid=True)
        assert await _ping(phone) == wire.PONG
        phone.w.close()


def test_phone_hello_proto_2_only_on_dac2() -> None:
    with pytest.raises(wire.ProtocolError):
        wire.parse_phone_hello(wire.encode_phone_hello(1, "1.6.0", proto=2))
    assert wire.parse_phone_hello(wire.encode_phone_hello(1, "1.6.0", proto=2), proto=2).proto == 2
    with pytest.raises(wire.ProtocolError):
        wire.parse_message(wire.encode_message(wire.REKEY, 0))  # not on DAC1
    assert wire.parse_message(wire.encode_message(wire.REKEY, 0), hybrid=True).kind == wire.REKEY
    with pytest.raises(wire.ProtocolError):
        wire.parse_message(wire.encode_message(wire.REKEY, 1), hybrid=True)


def test_speaks_dac2_by_version(monkeypatch) -> None:
    hello = wire.PhoneHello(1, "iphone", "1.2.0")
    monkeypatch.setitem(wire.DAC2_FIRST_VERSION, "iphone", None)
    assert not wire.speaks_dac2(hello)  # no floor: never
    monkeypatch.setitem(wire.DAC2_FIRST_VERSION, "iphone", "1.1.0")
    assert wire.speaks_dac2(hello)
    assert not wire.speaks_dac2(wire.PhoneHello(1, "iphone", "1.0.9"))
    assert not wire.speaks_dac2(wire.PhoneHello(1, "iphone", "garbage"))


def test_first_dac2_versions_are_the_shipping_releases() -> None:
    # Android 1.6.0 and the iPhone's first store release (1.0.0, its own numbering).
    assert wire.DAC2_FIRST_VERSION == {"android": "1.6.0", "iphone": "1.0.0"}
    assert wire.speaks_dac2(wire.PhoneHello(1, "android", "1.6.0"))
    assert not wire.speaks_dac2(wire.PhoneHello(1, "android", "1.5.0"))
    assert wire.speaks_dac2(wire.PhoneHello(1, "iphone", "1.0.0"))


# ─── signed away documents v2 ─────────────────────────────────────────────


def test_away_documents_v2_use_their_own_context(tmp_path) -> None:
    from domovoi import server_identity as si

    common = dict(device_id="d", noise_pub="n", tor_auth_pub="t", onion="o", port=80, house_noise_pub="h",
                  issued_at=1)
    v1 = si.away_doc(si.AWAY_STATUS_KIND, proto=1, **common)
    v2 = si.away_doc(si.AWAY_STATUS_KIND, proto=2, pq_id_commitment="Y29tbWl0", **common)
    assert si.away_message(v1).startswith(b"domovoi-away-status-v1\n")
    assert si.away_message(v2).startswith(b"domovoi-away-status-v2\n") and v2["pq"] == 1
    stripped = {k: v for k, v in v2.items() if k not in ("pq", "pq_id_commitment")}
    # A signature over v2 never verifies for the stripped document.
    seed = os.urandom(32)
    sig = si.sign(seed, si.away_message(v2))
    assert not si.verify(si.public_key_for(seed), si.away_message(stripped), sig)
    enroll = si.away_doc(si.AWAY_ENROLL_KIND, proto=2, pq_id_commitment="Y29tbWl0", **common)
    assert si.away_message(enroll).startswith(b"domovoi-away-enroll-v2\n")


def test_the_server_pq_identity_is_made_once_and_never_silently_again(tmp_path) -> None:
    from domovoi import server_identity as si

    ident = tmp_path / "server-identity.json"
    assert si.ensure_pq_identity(allowed=False, identity_file=ident) is None
    assert not si.pq_identity_path(ident).exists()
    first = si.ensure_pq_identity(allowed=True, identity_file=ident)
    assert first and si.ensure_pq_identity(allowed=True, identity_file=ident) == first
    assert si.pq_id_commitment(ident) == first


# ─── the listener image ──────────────────────────────────────────────────


def test_the_listener_image_uses_the_pinned_cryptography() -> None:
    import io
    import subprocess
    import sys
    import tarfile

    from domovoi.friend_houses import listener_runtime as lrt

    assert "friend_houses/pq.py" in lrt.SOURCES
    dockerfile = lrt.DOCKERFILE.read_text(encoding="utf-8")
    assert "python3-cryptography" not in dockerfile.split("FROM", 1)[1]
    assert "--require-hashes" in dockerfile and "--no-deps" in dockerfile
    with tarfile.open(fileobj=io.BytesIO(lrt.context_tar())) as tar:
        names = tar.getnames()
        req = tar.extractfile("requirements.txt").read().decode()
    assert "app/domovoi/friend_houses/pq.py" in names
    assert "cryptography==50.0.2" in req and "--hash=sha256:" in req
    assert int(req.split("cryptography==", 1)[1].split(".", 1)[0]) >= 48
    check = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "dev" / "fh_listener_requirements.py"),
                            "--check"], capture_output=True, text=True)
    assert check.returncode == 0, check.stdout + check.stderr


def test_mlkem_is_available_here() -> None:
    assert mlkem.MLKEM768PrivateKey  # the core's own check would say so otherwise


# ─── fast transfer: the pq halves ride OFFER and ANSWER ──────────────────


def test_offer_and_answer_carry_an_optional_pq_half() -> None:
    from domovoi.friend_houses import direct_wire as dw

    aid = os.urandom(16)
    offer = dw.Offer(dw.Purpose.TEST, 10, b"k" * 32, b"t" * 32, 3, (), b"p" * 32)
    assert dw.parse(dw.offer(aid, offer)).msg.pq_half == b"p" * 32
    plain = dw.Offer(dw.Purpose.TEST, 10, b"k" * 32, b"t" * 32, 3, ())
    assert dw.parse(dw.offer(aid, plain)).msg.pq_half is None
    answer = dw.Answer(True, None, 0, b"k" * 32, b"t" * 32, 3, (), b"q" * 32)
    assert dw.parse(dw.answer(aid, answer)).msg.pq_half == b"q" * 32
    with pytest.raises(dw.DirectBad):
        dw.parse(dw.offer(aid, plain) + b"x" * 31)
    with pytest.raises(ValueError):
        dw.offer(aid, dw.Offer(dw.Purpose.TEST, 10, b"k" * 32, b"t" * 32, 3, (), b"p" * 31))


def test_an_attempt_counts_as_protected_only_if_both_halves_went_over_dfh2() -> None:
    from domovoi.friend_houses import direct_service as ds

    for offer_dfh2, answer_dfh2, both in ((True, True, True), (True, False, False), (False, True, False)):
        live = ds._Live(SimpleNamespace(), SimpleNamespace())
        live.pq_half_initiator, live.pq_half_responder = b"i" * 32, b"r" * 32
        live.pq_offer_dfh2, live.pq_answer_dfh2 = offer_dfh2, answer_dfh2
        live.pq_settle()
        assert live.pq_halves_over_dfh2 is both
    live = ds._Live(SimpleNamespace(), SimpleNamespace())
    live.pq_half_initiator, live.pq_offer_dfh2, live.pq_answer_dfh2 = b"i" * 32, True, True
    live.pq_settle()
    assert live.pq_halves_over_dfh2 is False  # a half missing
    assert "pq_half" not in repr(dw_offer_repr())


def dw_offer_repr():
    from domovoi.friend_houses import direct_wire as dw

    return dw.Offer(dw.Purpose.TEST, 1, b"k" * 32, b"t" * 32, 3, (), b"s" * 32)


# ─── Testing r19: friending again after a removal ─────────────────────────


async def _ask_listener(tmp_path, state: fl.State, f, asker) -> object:
    server = await asyncio.start_server(lambda r, w: fl.handle_pairing(r, w, state), "127.0.0.1", 0)
    async with server:
        r, w = await asyncio.open_connection("127.0.0.1", _port(server))
        try:
            return await fp.ask(r, w, file=f, keys=asker.keys, statement=asker.h2.statement,
                                reach_private=b"\x03" * 32, name="B")
        except fp.PairingRefused as e:
            return e


async def test_a_house_with_no_friends_answers_v3_friend_requests(tmp_path, monkeypatch, capsys) -> None:
    """Testing r19 (BLOCKER): after a house removed its last friend (or on a
    fresh house that never had one), every new friend request was refused
    with "unknown protocol" for 42 minutes. With no friend the main onion
    isn't up, so the core writes no hello and no hello2.bin; the listener
    answered DFP3 only while hello2.bin existed, while the core went on
    handing out v3 friend files. Now the listener answers DFP3 on its own
    ML-KEM check. Friend, remove (no friends left: the hellos go), friend
    again, and friend a third house."""
    import time as _time

    from domovoi.friend_houses import service

    us = _house(tmp_path, "inviter")
    folder = tmp_path / "l"
    monkeypatch.setattr(service, "_listener_folder", lambda: folder)
    state = fl.State(folder, us.keys, pq_ok=True)
    for name in ("asker1", "asker2", "third"):
        # The house's state as the core leaves it after a removal of its
        # last friend: hellos gone (the main onion is down), a v3 friend file open.
        folder.mkdir(exist_ok=True)
        (folder / fl.HELLO_FILE).unlink(missing_ok=True)
        (folder / fl.HELLO2_FILE).unlink(missing_ok=True)
        invite_id = os.urandom(16)
        f = ff.parse(ff.make(us.keys, pairing_onion=bytes(32), invite_id=invite_id, expires_day=99999,
                             name="A", version=ff.VERSION_PQ).to_text())
        service._write_invites({invite_id.hex(): _time.time() + 86400}, {invite_id.hex(): ff.VERSION_PQ})
        asker = _house(tmp_path, name)
        code = await _ask_listener(tmp_path, state, f, asker)
        assert isinstance(code, str), (name, code)
    events = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    assert [e["event"] for e in events].count("request") == 3
    assert all(e["pairing"] == "3" for e in events if e["event"] == "request")
    # A listener whose own ML-KEM check failed still never answers DFP3.
    state_off = fl.State(folder, us.keys, pq_ok=False)
    invite_id = os.urandom(16)
    f = ff.parse(ff.make(us.keys, pairing_onion=bytes(32), invite_id=invite_id, expires_day=99999,
                         name="A", version=ff.VERSION_PQ).to_text())
    service._write_invites({invite_id.hex(): _time.time() + 86400}, {invite_id.hex(): ff.VERSION_PQ})
    assert isinstance(await _ask_listener(tmp_path, state_off, f, _house(tmp_path, "x")), fp.PairingRefused)


# ─── Retest 12: no DFH1 call to a friend that showed a v2 statement ──────


async def test_dial_never_calls_a_v2_friend_on_dfh1_while_our_hello2_is_missing(tmp_path, monkeypatch, seams) -> None:
    """Retest 12: a first accept right after this house's listener restarted
    (its DFH2 hello not yet written) called the new friend on DFH1, got the
    v1 statement every DFH1 answer carries, and refused it itself ("an
    older statement from a friend that showed a newer one"). Now a failed
    call with no connect at all."""
    import dataclasses

    monkeypatch.setattr(hybrid, "_HOUSE", {"core": True, "listener": True, "key_problem": None})  # ready, hello not yet
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    seen = dataclasses.replace(us.friend, v2_seen=True)            # not pinned: its statement had no DFH2 flag
    _plan(monkeypatch, hybrid.DialPlan(True, True, True, seen), None)
    connect, calls = _connector(1)
    with pytest.raises(fs.SessionRefused, match="isn't ready for DFH2 yet"):
        await fc.dial(connect, keys=them.keys, me=them.h1, friend=seen)
    assert calls == []


async def test_dial_never_falls_back_to_dfh1_for_a_v2_friend(tmp_path, monkeypatch, seams) -> None:
    import dataclasses

    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    seen = dataclasses.replace(us.friend, v2_seen=True)
    cutter = await _cutter()
    _plan(monkeypatch, hybrid.DialPlan(True, True, True, seen), them.h2)
    port = _port(cutter)
    connect, calls = _connector(port)
    async with cutter:
        with pytest.raises(fs.ClosedBeforeAnswer):
            await fc.dial(connect, keys=them.keys, me=them.h1, friend=seen)
    assert calls == [port] and ("fell_back",) not in seams          # one call, no DFH1 after it


async def test_a_v2_friend_with_an_allowance_may_still_be_called_on_dfh1(tmp_path, monkeypatch, seams) -> None:
    """The admin's allowance is what lets DFH1 through (_check_peer): the
    rule above leaves it alone."""
    import dataclasses

    us = _house(tmp_path, "us")
    allowed = dataclasses.replace(us.friend, v2_seen=True, classical_ok=True)
    assert not fc._v2_only(allowed) and fc._v2_only(dataclasses.replace(allowed, classical_ok=False))
    assert not fc._v2_only(us.friend)                               # a friend that never showed v2: as before


def test_pq_ready_again_sends_pending_deliveries_after_the_hellos(monkeypatch) -> None:
    """Retest 12: the 30 s retry waited for the DFH2 hello; now the pending
    requests and accepts go once it is written."""
    import asyncio

    from domovoi.friend_houses import service as svc

    order: list[str] = []

    async def write(onion=None):
        order.append("hellos")

    monkeypatch.setattr(svc, "write_listener_files", write)
    monkeypatch.setattr(svc, "schedule_deliveries", lambda: order.append("deliver"))
    monkeypatch.setitem(svc._STATE, "onions", {0: b"\x01" * 32})
    tasks: list = []
    monkeypatch.setattr(svc, "spawn", lambda coro, name: tasks.append(asyncio.ensure_future(coro)))

    async def go(ready: bool) -> None:
        monkeypatch.setattr(svc, "pq_ready", lambda: ready)
        svc._pq_changed()
        await asyncio.gather(*tasks)
        tasks.clear()

    asyncio.run(go(True))
    assert order == ["hellos", "deliver"]
    order.clear()
    asyncio.run(go(False))                                          # readiness went off: no deliveries
    assert order == ["hellos"]



def _friend_pq_of(house, *, pinned: bool, v2: bool = True, allowance: bool = False) -> hybrid.FriendPQ:
    from datetime import datetime, timedelta, timezone

    from domovoi.friend_houses import identity as fid

    now = datetime.now(timezone.utc)
    return hybrid.FriendPQ(
        id="f1", house_key=house.keys.house_key, session_key=house.keys.session_key,
        pq_since=now if pinned else None, pq_commit=b"\x07" * 32 if v2 else None,
        statement_version=fid.STATEMENT_V2 if v2 else 1, pq_problem=None, dfh1_at=None, classical_from=None,
        classical_until=(now + timedelta(days=1)) if allowance else None, classical_by=None,
        peer_proto=None, statement_at=1)


@pytest.mark.parametrize("pinned", [False, True], ids=["v2-seen", "pinned"])
async def test_a_not_ready_house_never_opens_a_classical_call_to_a_v2_friend(tmp_path, monkeypatch, seams,
                                                                              pinned) -> None:
    """Security on 874178eda: the state retest 12 hit is a house NOT ready
    (its listener restarted and hasn't reported), whose real plan
    (hybrid.plan_for(ready=False)) is classical: no connect all the same,
    so no refusal of our own and no "went back" mark at a friend that
    pinned us."""
    monkeypatch.setattr(hybrid, "_HOUSE", {"core": True, "listener": None, "key_problem": None})  # not heard yet
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    plan = hybrid.plan_for(_friend_pq_of(us, pinned=pinned), ready=False)
    assert not plan.hybrid_first                                   # the classical plan of a not-ready house
    _plan(monkeypatch, plan, None)
    connect, calls = _connector(1)
    with pytest.raises(fs.SessionRefused, match="isn't ready for DFH2 yet"):
        await fc.dial(connect, keys=them.keys, me=them.h1, friend=plan.friend)
    assert calls == []


async def test_a_not_ready_house_still_calls_a_friend_that_never_showed_v2(tmp_path, monkeypatch, seams) -> None:
    """As 1.5.0 did: a friend on v1 statements only is called classically."""
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    plan = hybrid.plan_for(_friend_pq_of(us, pinned=False, v2=False), ready=False)
    _plan(monkeypatch, plan, None)
    cutter = await _cutter()
    port = _port(cutter)
    connect, calls = _connector(port)
    async with cutter:
        with pytest.raises(fs.SessionRefused):
            await fc.dial(connect, keys=them.keys, me=them.h1, friend=plan.friend)
    assert calls == [port]                                         # it connected: the classical call was made


async def test_a_not_ready_house_may_call_a_v2_friend_it_has_an_allowance_for(tmp_path, monkeypatch, seams) -> None:
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    plan = hybrid.plan_for(_friend_pq_of(us, pinned=True, allowance=True), ready=False)
    _plan(monkeypatch, plan, None)
    cutter = await _cutter()
    port = _port(cutter)
    connect, calls = _connector(port)
    async with cutter:
        with pytest.raises(fs.SessionRefused):
            await fc.dial(connect, keys=them.keys, me=them.h1, friend=plan.friend)
    assert calls == [port]



@pytest.mark.parametrize(("house", "words"), [
    ({"core": True, "listener": None, "key_problem": None}, "isn't ready for DFH2 yet"),   # listener not heard yet
    ({"core": True, "listener": False, "key_problem": None}, "can't speak DFH2"),         # its check failed
    ({"core": False, "listener": True, "key_problem": None}, "can't speak DFH2"),
    ({"core": True, "listener": True, "key_problem": "missing"}, "can't speak DFH2"),     # no ML-DSA key
    ({"core": True, "listener": True, "key_problem": "unknown"}, "isn't ready for DFH2 yet"),  # couldn't read it
    ({"core": None, "listener": None, "key_problem": None}, "isn't ready for DFH2 yet"),   # nothing checked yet
], ids=["not-heard-yet", "listener-failed", "core-failed", "key-missing", "key-unknown", "nothing-yet"])
async def test_the_refusal_says_whether_this_house_is_not_ready_yet_or_cannot(tmp_path, monkeypatch, seams,
                                                                               house, words) -> None:
    """Security's nit on 780fb7163: a house settled as unable to speak DFH2
    says so, not "isn't ready yet"."""
    monkeypatch.setattr(hybrid, "_HOUSE", dict(house))
    us, them = _house(tmp_path, "us"), _house(tmp_path, "them")
    plan = hybrid.plan_for(_friend_pq_of(us, pinned=True), ready=False)
    _plan(monkeypatch, plan, None)
    connect, calls = _connector(1)
    with pytest.raises(fs.SessionRefused, match=words):
        await fc.dial(connect, keys=them.keys, me=them.h1, friend=plan.friend)
    assert calls == []



def test_unknown_readiness_is_never_unable(monkeypatch) -> None:
    """CI on 251426847: "not known yet" must never read as "can't"."""
    for house, unable in [
        ({"core": None, "listener": None, "key_problem": None}, False),
        ({"core": True, "listener": None, "key_problem": None}, False),
        ({"core": True, "listener": True, "key_problem": "unknown"}, False),
        ({"core": False, "listener": None, "key_problem": None}, True),
        ({"core": True, "listener": False, "key_problem": None}, True),
        ({"core": True, "listener": True, "key_problem": "missing"}, True),
    ]:
        monkeypatch.setattr(hybrid, "_HOUSE", dict(house))
        assert hybrid.house_unable() is unable, house


def test_readiness_left_by_one_test_is_gone_in_the_next_part_1() -> None:
    hybrid._HOUSE.update(key_problem="unknown", listener=False)      # what a service start can leave


def test_readiness_left_by_one_test_is_gone_in_the_next_part_2() -> None:
    assert hybrid._HOUSE.get("listener") is not False and hybrid._HOUSE.get("key_problem") != "unknown"



def test_an_unknown_key_state_offers_no_new_key(monkeypatch) -> None:
    """R8-PQ-5: a database hiccup at start ("unknown") said "key missing" and
    offered "Make a new key", which replaces a likely good key."""
    from domovoi.friend_houses import pq_labels as L

    monkeypatch.setattr(hybrid, "_HOUSE", {"core": True, "listener": True, "key_problem": "unknown"})
    st = hybrid.house_state()
    assert st["problem"] == "key_unknown" and st["action"] is None and st["text"] == L.HOUSE_KEY_UNKNOWN
    monkeypatch.setattr(hybrid, "_HOUSE", {"core": True, "listener": True, "key_problem": "missing"})
    st = hybrid.house_state()
    assert st["problem"] == "key_missing" and st["action"] == L.NEW_KEY_BUTTON


@pytest.mark.parametrize("problem", ["unknown", None])
async def test_the_new_key_route_refuses_unless_the_key_is_missing(monkeypatch, problem) -> None:
    """The route takes "Make a new key" only for a key known to be missing:
    the same house_state() decision as the page."""
    from fastapi import HTTPException

    from domovoi import main

    made: list[bool] = []

    async def make() -> bool:
        made.append(True)
        return True

    monkeypatch.setattr(hybrid, "make_new_key", make)
    monkeypatch.setattr(hybrid, "_HOUSE", {"core": True, "listener": True, "key_problem": problem})
    with pytest.raises(HTTPException) as exc:
        await main.admin_friend_houses_new_pq_key()
    assert exc.value.status_code == 409 and made == []
    from domovoi.friend_houses import service as svc

    monkeypatch.setattr(svc, "listener_files_soon", lambda **kw: None)
    monkeypatch.setattr(hybrid, "_HOUSE", {"core": True, "listener": True, "key_problem": "missing"})
    assert (await main.admin_friend_houses_new_pq_key()) == {"made": True} and made == [True]


async def test_an_unknown_key_state_is_read_again_and_clears(monkeypatch) -> None:
    """R8-PQ-5 (3): one failed read at start no longer lasts until a restart."""
    from types import SimpleNamespace as NS

    from domovoi.friend_houses import identity as fid
    from domovoi.friend_houses import service as svc

    monkeypatch.setattr(hybrid, "_HOUSE", {"core": True, "listener": True, "key_problem": "unknown"})
    monkeypatch.setattr(svc, "_HYBRID_STARTED", {"done": True})
    monkeypatch.setattr(hybrid, "core_check", lambda: True)
    monkeypatch.setattr(fid, "load", lambda: NS(mldsa_seed=b"s"))
    reads: list[str] = []

    async def epoch():
        return b"\x01" * 8

    async def read_ok(keys):
        reads.append("read")
        hybrid._HOUSE["key_problem"] = None
        return keys

    changed: list[bool] = []
    monkeypatch.setattr(svc, "current_epoch", epoch)
    monkeypatch.setattr(hybrid, "ensure_own_key", read_ok)
    monkeypatch.setattr(svc, "_pq_changed", lambda: changed.append(True))
    await svc._hybrid_start()
    assert reads == ["read"] and hybrid._HOUSE["key_problem"] is None and changed == [True]
    await svc._hybrid_start()                                     # known now: not read again
    assert reads == ["read"]


def test_the_retry_pass_asks_for_a_reconcile_only_while_the_key_state_is_unknown(monkeypatch) -> None:
    from domovoi.friend_houses import service as svc

    asked: list[str] = []
    monkeypatch.setattr(svc, "schedule_reconcile", lambda why="": asked.append(why))
    for problem, want in [("unknown", 1), (None, 0), ("missing", 0)]:
        asked.clear()
        monkeypatch.setattr(hybrid, "_HOUSE", {"core": True, "listener": True, "key_problem": problem})
        svc._recheck_unknown_key()
        assert len(asked) == want, problem
