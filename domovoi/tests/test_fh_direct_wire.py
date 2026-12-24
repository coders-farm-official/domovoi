"""Fast transfer's signalling on the wire (direct_wire.py) and in the
listener: the DIRECT frame layouts, the refusal order, the reasons and
their sentences, the shared MAC vectors with the helper, and the
listener's rules (protocol 3 first, its own budget, unknown types).
No database."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from domovoi.friend_houses import budget as fb
from domovoi.friend_houses import direct_wire as dw
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import plugin_wire as pw
from domovoi.friend_houses import session as fs

AID = bytes(range(16))
KEY, TOKEN = b"\x11" * 32, b"\x22" * 32
VECTORS = Path(__file__).resolve().parents[1] / "fh_direct" / "test" / "vectors.json"


def _cands(n=2):
    return tuple(dw.candidate(4, dw.Kind.STUN, 40000 + i, f"203.0.113.{i + 1}") for i in range(n))


# ─── round trips ──────────────────────────────────────────────────────────


def test_every_type_round_trips() -> None:
    frames = [
        dw.status(dw.Status(dw.F_ON_FOR_FRIEND | dw.F_CONSENT, dw.Router.UPNP, dw.Nat.KEEPS_PORT, 1)),
        dw.offer(AID, dw.Offer(dw.Purpose.TEST, 4 << 20, KEY, TOKEN, dw.STEPS_DIAL | dw.STEPS_PUNCH,
                               _cands() + (dw.candidate(6, dw.Kind.IPV6, 6372, "2001:db8::5"),))),
        dw.answer(AID, dw.Answer(True, None, 0, KEY, TOKEN, dw.STEPS_DIAL, _cands(1))),
        dw.answer(AID, dw.Answer(False, dw.Reason.NO_CONSENT, 60)),
        dw.go(AID, dw.Go(dw.Step.PUNCH, 400)),
        dw.result(AID, dw.Result(True, dw.Step.DIAL_BACK, None, 0, int(dw.Kind.UPNP))),
        dw.result(AID, dw.Result(False, None, dw.Reason.NO_PACKETS, 0, 0)),
        dw.cancel(AID, dw.Cancel(dw.Reason.CANCELLED, 0)),
    ]
    for body in frames:
        assert dw.BODY_MIN <= len(body) <= dw.BODY_MAX
        f = dw.parse(body)
        assert f.attempt_id == (dw.STATUS_ATTEMPT if f.type is dw.Type.STATUS else AID)
    offer = dw.parse(frames[1]).msg
    assert offer.key == KEY and offer.token == TOKEN and len(offer.candidates) == 3
    assert offer.candidates[2].address == "2001:db8::5"
    refusal = dw.parse(frames[3]).msg
    assert refusal.accept is False and refusal.reason is dw.Reason.NO_CONSENT and refusal.retry_after == 60


def test_status_carries_no_address() -> None:
    body = dw.status(dw.Status(dw.F_KNOWN, dw.Router.IGD2, dw.Nat.CHANGES_PORT, 7))
    assert len(body) == dw.HEADER.size + 6  # flags, router, NAT label, version: nothing else


@pytest.mark.parametrize("body", [
    b"",
    b"\x01" * (dw.BODY_MIN - 1),
    b"\x01" * (dw.BODY_MAX + 1),
])
def test_size_is_checked_first(body) -> None:
    with pytest.raises(dw.DirectBad):
        dw.parse(body)


def test_unknown_version_or_type_names_the_attempt() -> None:
    good = dw.cancel(AID, dw.Cancel(dw.Reason.CANCELLED, 0))
    for bad in (bytes([2]) + good[1:], good[:1] + bytes([99]) + good[2:]):
        with pytest.raises(dw.UnknownDirect) as e:
            dw.parse(bad)
        assert e.value.attempt_id == AID


def test_exact_length_and_values() -> None:
    good = dw.go(AID, dw.Go(dw.Step.DIAL, 0))
    with pytest.raises(dw.DirectBad):
        dw.parse(good + b"\x00")                      # trailing
    with pytest.raises(dw.DirectBad):
        dw.parse(good[:-1])                           # short
    with pytest.raises(dw.DirectBad):
        dw.parse(good[:18] + bytes([9]) + good[19:])  # unknown step
    too_late = bytearray(good)
    too_late[-4:] = (dw.MAX_DELAY_MS + 1).to_bytes(4, "big")
    with pytest.raises(dw.DirectBad):
        dw.parse(bytes(too_late))
    st = bytearray(dw.status(dw.Status(0, dw.Router.NONE, dw.Nat.UNKNOWN, 1)))
    st[18:20] = (0x8000).to_bytes(2, "big")           # an unknown flag
    with pytest.raises(dw.DirectBad):
        dw.parse(bytes(st))
    st = bytearray(dw.status(dw.Status(0, dw.Router.NONE, dw.Nat.UNKNOWN, 1)))
    st[2:18] = AID                                    # STATUS with an attempt id
    with pytest.raises(dw.DirectBad):
        dw.parse(bytes(st))
    zero = bytearray(good)
    zero[2:18] = dw.STATUS_ATTEMPT                    # an attempt frame without one
    with pytest.raises(dw.DirectBad):
        dw.parse(bytes(zero))
    refusal = bytearray(dw.answer(AID, dw.Answer(False, dw.Reason.BUSY, 5)))
    refusal[19] = 200                                 # an unknown reason
    with pytest.raises(dw.DirectBad):
        dw.parse(bytes(refusal))


@pytest.mark.parametrize("address", ["127.0.0.1", "0.0.0.0", "224.0.0.251", "255.255.255.255",
                                     "169.254.0.9", "::1", "fe80::1", "ff02::1", "::ffff:203.0.113.1"])
def test_a_candidate_never_points_at_loopback_multicast_or_link_local(address) -> None:
    family = 6 if ":" in address else 4
    with pytest.raises(ValueError):
        dw.candidate(family, dw.Kind.LAN, 6372, address)
    # ...and a frame carrying one is refused
    good = dw.offer(AID, dw.Offer(dw.Purpose.TEST, 1, KEY, TOKEN, dw.STEPS_DIAL, _cands(1)))
    if family == 4:
        raw = bytearray(good)
        import ipaddress

        raw[-4:] = ipaddress.ip_address(address).packed
        with pytest.raises(dw.DirectBad):
            dw.parse(bytes(raw))


def test_candidates_are_capped_and_unique() -> None:
    with pytest.raises(ValueError):
        dw.offer(AID, dw.Offer(dw.Purpose.TEST, 1, KEY, TOKEN, dw.STEPS_DIAL, _cands(17)))
    one = _cands(1)
    with pytest.raises(ValueError):
        dw.offer(AID, dw.Offer(dw.Purpose.TEST, 1, KEY, TOKEN, dw.STEPS_DIAL, one + one))
    raw = bytearray(dw.offer(AID, dw.Offer(dw.Purpose.TEST, 1, KEY, TOKEN, dw.STEPS_DIAL, _cands(16))))
    raw[18 + 1 + 8 + 64 + 1] = 17                    # the count says 17
    with pytest.raises(dw.DirectBad):
        dw.parse(bytes(raw))
    # a family/size mismatch
    raw = bytearray(dw.offer(AID, dw.Offer(dw.Purpose.TEST, 1, KEY, TOKEN, dw.STEPS_DIAL, _cands(1))))
    raw[-8] = 6
    with pytest.raises(dw.DirectBad):
        dw.parse(bytes(raw))


def test_steps_must_name_something() -> None:
    raw = bytearray(dw.offer(AID, dw.Offer(dw.Purpose.TEST, 1, KEY, TOKEN, dw.STEPS_DIAL, ())))
    raw[18 + 1 + 8 + 64] = 0
    with pytest.raises(dw.DirectBad):
        dw.parse(bytes(raw))


# ─── reasons ──────────────────────────────────────────────────────────────


def test_every_reason_has_a_plain_sentence_and_a_code() -> None:
    for r in dw.Reason:
        text = dw.sentence(r, friend="The Smiths", house="this house", person="Sam")
        assert text and text[0].isupper() and text.endswith(".")
        assert "_" not in text and "{" not in text
        assert dw.reason_from_code(dw.REASON_CODES[r]) is r
    assert dw.sentence(dw.Reason.NO_CONSENT, friend="The Smiths") == \
        "The Smiths hasn't agreed to share their internet address with you yet."
    assert dw.sentence(dw.Reason.NOT_AVAILABLE) == "Fast transfer isn't available on a Mac house yet."
    assert dw.reason_from_code("nope") is None


def test_the_public_words_never_name_the_library() -> None:
    banned = "hyper" + "swarm"
    for r in dw.Reason:
        assert banned not in dw.sentence(r).lower()


# ─── the MACs: shared vectors with the helper ─────────────────────────────


def test_probe_and_stream_auth_match_the_helpers_vectors() -> None:
    v = json.loads(VECTORS.read_text(encoding="utf-8"))
    ta, tb = bytes.fromhex(v["token_a"]), bytes.fromhex(v["token_b"])
    aid, hh = bytes.fromhex(v["attempt_id"]), bytes.fromhex(v["handshake_hash"])
    for p in v["probes"]:
        assert dw.probe(ta, tb, p["direction"], aid, p["seq"]).hex() == p["packet"]
    assert len(bytes.fromhex(v["probes"][0]["packet"])) == dw.PROBE_SIZE
    assert dw.stream_auth(ta, tb, True, hh).hex() == v["stream_auth_initiator"]
    assert dw.stream_auth(ta, tb, False, hh).hex() == v["stream_auth_responder"]
    assert dw.stream_auth(tb, ta, True, hh).hex() != v["stream_auth_initiator"]


def test_the_direct_pq_psk_matches_the_helpers_vectors() -> None:
    v = json.loads(VECTORS.read_text(encoding="utf-8"))
    aid = bytes.fromhex(v["attempt_id"])
    hi, hr = bytes.fromhex(v["pq"]["pq_half_initiator"]), bytes.fromhex(v["pq"]["pq_half_responder"])
    assert dw.direct_pq_psk(aid, hi, hr).hex() == v["pq"]["psk"]
    assert dw.direct_pq_psk(aid, hr, hi).hex() != v["pq"]["psk"]  # the initiator's half goes first
    assert dw.direct_pq_psk(bytes(16), hi, hr).hex() != v["pq"]["psk"]  # bound to the attempt
    # The first frame over the mixed hash (hash' = SHA-256(hash || psk)).
    ta, tb = bytes.fromhex(v["token_a"]), bytes.fromhex(v["token_b"])
    mixed = bytes.fromhex(v["pq"]["hash_mixed"])
    assert dw.stream_auth(ta, tb, True, mixed).hex() == v["pq"]["stream_auth_initiator"]
    assert dw.stream_auth(ta, tb, False, mixed).hex() == v["pq"]["stream_auth_responder"]
    for bad in ((bytes(15), hi, hr), (aid, hi[:31], hr), (aid, hi, hr + b"\x00")):
        with pytest.raises(ValueError):
            dw.direct_pq_psk(*bad)


def test_the_helpers_psk_field_and_the_per_attempt_mark() -> None:
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    v = json.loads(VECTORS.read_text(encoding="utf-8"))
    a = dr.Attempt(bytes.fromhex(v["attempt_id"]), "f1", initiator=True, purpose=dw.Purpose.TEST)
    live = ds._Live(a, None)  # type: ignore[arg-type]
    assert ds.attempt_pq_fields(live) == {}  # no halves: classical, and no psk sent
    live.pq_half_initiator = bytes.fromhex(v["pq"]["pq_half_initiator"])
    assert ds.attempt_pq_fields(live) == {}
    live.pq_half_responder = bytes.fromhex(v["pq"]["pq_half_responder"])
    assert ds.attempt_pq_fields(live) == {"psk": v["pq"]["psk"]}
    assert v["pq"]["psk"] not in repr(live) and "pq_half" not in repr(live).replace("pq_halves", "")
    # Protected only if the helper mixed it in AND both halves came over DFH2.
    ds._mark_pq(live, {"ok": True, "pq": True})
    assert live.pq_protected is False
    live.pq_halves_over_dfh2 = True
    ds._mark_pq(live, {"ok": True, "pq": False})
    assert live.pq_protected is False
    ds._mark_pq(live, {"ok": True})
    assert live.pq_protected is False
    ds._mark_pq(live, {"ok": True, "pq": True})
    assert live.pq_protected is True


# ─── the session and the listener ─────────────────────────────────────────


def test_the_session_knows_direct_with_its_cap() -> None:
    assert fs.Kind.DIRECT == 0x70
    fs._check_body(fs.Kind.DIRECT, b"\x01" * 20)
    with pytest.raises(fs.SessionRefused):
        fs._check_body(fs.Kind.DIRECT, b"\x01" * 4097)
    assert fs.PROTO_SENT == fs.PROTO_DIRECT == 3
    assert pw.parse_caps(pw.encode_caps(["games"])).proto == 3
    assert pw.parse_caps(pw.encode_caps([], proto=2)).proto == 2  # a 1.5 house's CAPS still parses


def test_the_listener_container_carries_direct_wire() -> None:
    from domovoi.friend_houses import listener_runtime as lrt

    assert "friend_houses/direct_wire.py" in lrt.SOURCES


EPOCH = b"\x03" * 8


def _hello(keys, epoch=EPOCH):
    return fs.Hello(keys.address_statement(bytes(32), 1_800_000_000), epoch)


async def _listener(tmp_path, keys, friend):
    folder = tmp_path / "listener"
    folder.mkdir(exist_ok=True)
    (folder / fl.HELLO_FILE).write_bytes(_hello(keys, b"\x02" * 8).to_bytes())
    path = folder / fl.FRIENDS_FILE
    path.write_text(json.dumps({friend.session_key.hex(): {"house": friend.house_key.hex(), "pending": False}}),
                    encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    state = fl.State(folder, keys)
    server = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], state


async def _call(port, keys, peer):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    return await fs.initiate(r, w, keys=keys, me=_hello(keys), friend=fs.Friend(peer.house_key, peer.session_key))


def _events(capsys) -> list[dict]:
    return [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]


async def test_direct_needs_a_protocol_3_caps_first(tmp_path, capsys) -> None:
    a, b = fid.create(tmp_path / "a.json"), fid.create(tmp_path / "b.json")
    server, port, _ = await _listener(tmp_path, b, a)
    body = dw.cancel(AID, dw.Cancel(dw.Reason.CANCELLED, 0))
    async with server:
        sess = await _call(port, a, b)
        await sess.send(fs.Kind.DIRECT, body)          # no CAPS: closed
        with pytest.raises(fs.SessionRefused):
            await sess.recv(timeout=5)
        sess = await _call(port, a, b)
        await sess.send(fs.Kind.CAPS, pw.encode_caps([], proto=2))
        await sess.send(fs.Kind.DIRECT, body)          # a 1.5 CAPS: closed
        with pytest.raises(fs.SessionRefused):
            await sess.recv(timeout=5)
        sess = await _call(port, a, b)
        await sess.send(fs.Kind.CAPS, pw.encode_caps([]))
        await sess.send(fs.Kind.DIRECT, body)
        assert await sess.ping() >= 0                  # taken, the connection stays
        await sess.close()                             # or the server waits out its idle timeout
    direct = [e for e in _events(capsys) if e["event"] == "direct"]
    assert direct == [{"event": "direct", "house": a.house_key.hex(), "body": body.hex(), "hybrid": "0"}]


async def test_unknown_type_is_reported_and_broken_frames_close(tmp_path, capsys) -> None:
    a, b = fid.create(tmp_path / "a.json"), fid.create(tmp_path / "b.json")
    server, port, _ = await _listener(tmp_path, b, a)
    good = dw.cancel(AID, dw.Cancel(dw.Reason.CANCELLED, 0))
    async with server:
        sess = await _call(port, a, b)
        await sess.send(fs.Kind.CAPS, pw.encode_caps([]))
        await sess.send(fs.Kind.DIRECT, good[:1] + bytes([42]) + good[2:])
        assert await sess.ping() >= 0                  # unknown type: reported, connection stays
        await sess.send(fs.Kind.DIRECT, good + b"\x00")  # broken: closed
        with pytest.raises(fs.SessionRefused):
            await sess.recv(timeout=5)
    events = _events(capsys)
    assert {"event": "direct_unknown", "house": a.house_key.hex(), "attempt": AID.hex()} in events
    assert not [e for e in events if e["event"] == "direct"]


async def test_direct_frames_spend_their_own_budget(tmp_path, capsys, monkeypatch) -> None:
    monkeypatch.setattr(fb, "DIRECT_FRIEND_BURST", 3)
    a, b = fid.create(tmp_path / "a.json"), fid.create(tmp_path / "b.json")
    server, port, state = await _listener(tmp_path, b, a)
    body = dw.cancel(AID, dw.Cancel(dw.Reason.CANCELLED, 0))
    async with server:
        sess = await _call(port, a, b)
        await sess.send(fs.Kind.CAPS, pw.encode_caps([]))
        for _ in range(4):
            await sess.send(fs.Kind.DIRECT, body)
        with pytest.raises(fs.SessionRefused):
            await sess.recv(timeout=5)                 # the fourth closed it
    assert len([e for e in _events(capsys) if e["event"] == "direct"]) == 3
    assert state.message_allowed(a.house_key)          # people's budget untouched


def test_the_direct_budget_bounds_the_house() -> None:
    t = [0.0]
    b = fb.DirectBudgets(lambda: t[0])
    let = sum(b.spend(bytes([i]) * 32) for i in range(10) for _ in range(fb.DIRECT_FRIEND_BURST))
    assert let == fb.DIRECT_HOUSE_BURST


def test_r8m_all_of_0_0_0_0_slash_8_is_unusable_like_the_helper_says() -> None:
    import ipaddress

    for text in ("0.0.0.0", "0.1.2.3", "0.255.0.1"):
        assert not dw.usable(ipaddress.ip_address(text)), text
    assert dw.usable(ipaddress.ip_address("192.168.1.20")) and dw.usable(ipaddress.ip_address("1.2.3.4"))
