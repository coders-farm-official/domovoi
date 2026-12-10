"""Play Online over a real Friend Houses connection on loopback (SDK 1.19).

Core's ``LoopbackPair`` (``domovoi/friend_houses/loopback.py``) runs house
B's real listener on 127.0.0.1 and has house A dial it with a real Noise
session and real signed envelopes; no Tor, no Docker. This process is one
of the two houses, with its real plugin mail service and our games hub:

* receiving (this process is B): the friend's hello, invite, table, view
  and a picture cross the wire, B's listener checks and ACKs each, core
  stores and decodes them (our decoder; core's image helper for the
  picture), and our link puts them on our player's screen;
* sending (this process is A): our hub's mail and a picture leave through
  core's real outbox and sender, cross the wire, and B's real listener
  accepts and reports each as a signed plugin mail of ours.

Run from the core checkout's environment with core's test fixtures:
  pytest -p domovoi.tests.conftest plugins/games/tests/test_loopback.py
(TEST_DATABASE_URL pointing at a migrated 1.5.0 test database).
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import random
import struct
import sys
from pathlib import Path

import pytest

pytest.importorskip("domovoi.friend_houses.loopback")
from domovoi.friend_houses import envelope as fe  # noqa: E402
from domovoi.friend_houses import plugin_mail as pm  # noqa: E402
from domovoi.friend_houses import plugin_sender as ps  # noqa: E402
from domovoi.friend_houses.loopback import LoopbackPair  # noqa: E402
from domovoi.plugins_runtime import isolated as iso  # noqa: E402
from domovoi.sdk.friend_houses import FriendHousesAPI  # noqa: E402
from domovoi.tests.fh_plugin_mail_kit import (  # noqa: E402,F401  (fixtures)
    fake_docker, frame, house, q, settle,
)
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: E402,F401

from domovoi_isolated_games import decode  # noqa: E402
from domovoi_plugin_games.hub import Hub  # noqa: E402
from domovoi_plugin_games.link import contract as c  # noqa: E402
from domovoi_plugin_games.link import pictures as pix  # noqa: E402
from domovoi_plugin_games.link.fh import FriendHousesTransport  # noqa: E402
from domovoi_plugin_games.link.link import Link  # noqa: E402

sys.path.insert(0, str(Path(__file__).parents[2] / "cards"))
from domovoi_plugin_cards.games import CardGames  # noqa: E402

ROOM = "QSPH"


def our_decoder(rid, kind, meta, payload):
    """The decoder container: our decoder for mail, core's own image helper
    for a picture (both are what the real container runs)."""
    if kind == iso.KIND_IMAGE:
        from domovoi import image_safety
        sys.modules.setdefault("domovoi_image_safety", image_safety)
        from domovoi.plugins_runtime import isolated_helper
        w, h, ch, px = isolated_helper.decode_pixels(payload)
        return frame(rid, iso.STATUS_PIXELS, struct.pack(">HHB", w, h, ch) + px)
    try:
        value = decode.main(payload, meta)
    except Exception as e:  # noqa: BLE001 — a refusal
        return frame(rid, 1, str(e).encode())
    return frame(rid, 0, json.dumps(value).encode())


def webp(color: str, size=(96, 72)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "WEBP", lossless=True)
    return buf.getvalue()


def games_on(house, monkeypatch):
    """Our hub and link on core's real SDK object, our decoder in the pool."""
    monkeypatch.setattr(ps, "gate_open", lambda: True)
    monkeypatch.setattr(ps, "wake", lambda friend_id: None)   # the tests drive the sender
    api = FriendHousesAPI("games", permitted=True)
    hub = Hub(lambda: CardGames().game_types(), rng=random.Random(3))
    link = Link(hub, FriendHousesTransport(api))
    hub.attach_link(link)
    api.on_mail(link.on_mail, c.SCHEMA, images=True)
    house.pool.answer = our_decoder
    house.pool.set_schema(c.SCHEMA)
    return api, hub, link


async def send_until_acked(pair, env, unavailable: list[int]) -> None:
    """What a real sender does: the same envelope again after a NACK that
    says "try later" (core's mail store once deadlocked with our own reply
    and answered UNAVAILABLE; fixed in core 1.5.0, kept as a real sender
    behaves); here without the 10 s wait."""
    for _ in range(5):
        answer = await pair.mail("games", b"", env=env)
        if answer.acked:
            return
        assert answer.reason is fs_unavailable(), answer
        unavailable.append(1)
        await asyncio.sleep(0.05)
    raise AssertionError("never ACKed")


def fs_unavailable():
    from domovoi.friend_houses import session as fs
    return fs.Nack.UNAVAILABLE


def drain(conn) -> list[dict]:
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out


# ─── receiving: this process is B ────────────────────────────────────────


async def test_a_friends_table_reaches_our_player_over_the_wire(house, tmp_path, monkeypatch):
    api, hub, link = games_on(house, monkeypatch)
    unavailable: list[int] = []
    try:
        async with LoopbackPair(tmp_path, apps=("games",)) as pair:
            await pair.befriend()
            fid = pair.b.plugin_house_id("games", pair.a.house_key)

            async def mail(msg: dict | None = None, env=None) -> None:
                env = env or pair.envelope("games", c.encode({"v": 1, **msg}))
                await send_until_acked(pair, env, unavailable)
                await settle()

            await mail({"t": "hello", "proto": [c.PROTO], "games": {"countdown": 1, "gofish": 1, "spades": 1}})
            assert fid in link.peers and link.peers[fid]["games"]["countdown"] == 1

            sam = hub.connect()
            hub.receive(sam, {"t": "hello", "profile": {"id": "p-sam-00001", "name": "Sam"}})
            await mail({"t": "invite", "invite": "a1b2c3d4e5f60718", "room": ROOM, "game": "countdown",
                        "game_v": 1, "game_name": "Countdown", "host_name": "Alex", "seats": 3,
                        "mode": "live", "expires": 4_000_000_000})
            invites = [m for m in drain(sam) if m["t"] == "invites"][-1]["invites"]
            assert invites[0]["host_name"] == "Alex" and invites[0]["house"] == fid
            hub.receive(sam, {"t": "accept_invite", "house": fid, "invite": "a1b2c3d4e5f60718"})
            await link.drain()

            me = f"{'f' * 32}|p-sam-00001"
            await mail({"t": "room", "room": ROOM, "n": 1, "info": {
                "game": {"id": "countdown", "name": "Countdown", "plugin": "cards", "min_players": 2,
                         "max_players": 8, "description": "", "options": [], "online": True},
                "host": "p-alex-0001", "state": "playing", "options": {}, "mode": "live", "players": [
                    {"id": "p-alex-0001", "name": "Alex", "color": "#e0563b", "connected": True},
                    {"id": me, "name": "Sam", "color": "#3d7fd9", "connected": True, "mine": True}]}})
            raw = webp("#3d7fd9")
            ref = pix.ref_of("data:image/webp;base64," + base64.b64encode(raw).decode())
            await mail({"t": "view", "room": ROOM, "player": "p-sam-00001", "n": 2,
                        "view": {"game": "countdown", "turn": "p-alex-0001", "you": me,
                                 "picture": pix.PREFIX + ref}})
            msgs = drain(sam)
            room = [m for m in msgs if m["t"] == "room"][-1]["room"]
            assert room["remote"] and room["me"] == me and [p["name"] for p in room["players"]] == ["Alex", "Sam"]
            assert [m for m in msgs if m["t"] == "view"][-1]["view"]["picture"] == ""   # still on its way

            # The picture: an image mail on the wire, opened by core's image helper.
            env = fe.plugin_mail(pair.a, to=pair.b.house_key, slug="games",
                                 payload=fe.image_payload(pix.tag_for(ROOM, ref), raw), ttl_s=600,
                                 epoch=pair.epoch_a, seq=pair._seq + 1, sent_at=int(__import__("time").time()),
                                 version=fe.PLUGIN_BODY_IMAGE)
            pair._seq += 1
            await mail(env=env)
            await link.drain()
            shown = [m for m in drain(sam) if m["t"] == "view"][-1]["view"]["picture"]
            assert shown.startswith("data:image/png;base64,")         # this house's core's PNG
            png = base64.b64decode(shown.split(",", 1)[1])
            assert png.startswith(iso.PNG_MAGIC) and raw not in png
        print(f"\nloopback: {len(unavailable)} of 6 mails were answered 'unavailable' first")
    finally:
        await link.drain()
        api.teardown()


# ─── sending: this process is A ──────────────────────────────────────────


async def _round(friend_id: str = "fa"):
    sender = ps._Sender(friend_id)
    try:
        return await sender.round()
    finally:
        sender.drop()
        await asyncio.gather(*list(pm._TASKS), return_exceptions=True)


async def test_our_table_leaves_through_cores_sender_and_the_friends_listener_takes_it(
        house, tmp_path, monkeypatch):
    api, hub, link = games_on(house, monkeypatch)
    pair = LoopbackPair(tmp_path, apps=("games",), home="a")
    await pair.__aenter__()
    try:
        await pair.befriend()
        fid = pair.a.plugin_house_id("games", pair.b.house_key)
        await link.refresh_friends()                                   # says hello
        assert [f["house_id"] for f in link.friends] == [fid]
        link.peers[fid] = {"proto": [c.PROTO], "games": {"countdown": 1, "gofish": 1, "spades": 1}, "at": 0.0}

        alex = hub.connect()
        hub.receive(alex, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}})
        hub.receive(alex, {"t": "create", "game": "countdown"})
        room = next(iter(hub.rooms.values()))
        hub.receive(alex, {"t": "invite", "house": fid})
        rid = f"{fid}|p-sam-00001"
        hub.remote_join(room.code, rid, "Sam", "#3d7fd9")
        mine = "data:image/webp;base64," + base64.b64encode(webp("#e0563b", (640, 480))).decode()
        link.forward(rid, {"t": "view", "view": {"game": "countdown", "picture": mine}}, room)
        await link.drain()
        assert len(await q("SELECT 1 FROM friend_houses_plugin_outbox")) >= 4

        for _ in range(4):                                             # until the outbox is empty
            await _round()
            if not await q("SELECT 1 FROM friend_houses_plugin_outbox"):
                break
        assert await q("SELECT 1 FROM friend_houses_plugin_outbox") == []

        bodies = [fe.parse(bytes.fromhex(e["envelope"]), sender=pair.a.house_key,
                           recipient=pair.b.house_key).plugin
                  for e in pair.events if e["event"] == "plugin_mail"]
        assert all(b.slug == "games" for b in bodies)
        data = [decode.main(b.payload, {}) for b in bodies if not b.is_image]
        kinds = [m["t"] for m in data]
        assert "hello" in kinds and "invite" in kinds and "view" in kinds
        invite = next(m for m in data if m["t"] == "invite")
        assert invite["room"] == room.code and invite["host_name"] == "Alex" and invite["mode"] == "live"
        view = next(m for m in data if m["t"] == "view")
        assert view["view"]["picture"] == pix.PREFIX + pix.ref_of(mine)  # a reference, never the bytes

        (image,) = [b for b in bodies if b.is_image]
        tag, png = image.image()
        assert tag == pix.tag_for(room.code, pix.ref_of(mine))
        assert png.startswith(iso.PNG_MAGIC) and len(png) + len(tag) + 1 <= 16 * 1024
        from PIL import Image
        assert Image.open(io.BytesIO(png)).size == (640, 480)         # one colour: fits lossless
    finally:
        await link.drain()
        api.teardown()
        await pair.__aexit__(None, None, None)
