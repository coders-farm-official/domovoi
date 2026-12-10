"""Play Online through Domovoi core's REAL plugin mail pipeline (SDK 1.19).

Core's own test kit (domovoi/tests/fh_plugin_mail_kit.py) gives a house
with its database, plugin mail service and decoder pool. The decoder
process is the kit's stand-in (no Docker) but it runs OUR decoder
function, so a friend's mail goes:

  a signed plugin envelope → core stores it → our decoder → core's checks
  and our schema → FriendText wrap → our Link.on_mail → the hub

and the hub's answers go through ``sdk.friend_houses.send_mail`` into
core's outbox, where we read them back with our decoder.

Run from the core checkout's environment with core's test fixtures:
  pytest -p domovoi.tests.conftest plugins/games/tests/test_fh_core.py
(TEST_DATABASE_URL pointing at a migrated 1.5.0 test database).
"""

from __future__ import annotations

import base64
import io
import json
import random
import struct
import sys
import time
from pathlib import Path

import pytest

kit = pytest.importorskip("domovoi.tests.fh_plugin_mail_kit")
from domovoi.friend_houses import envelope as fe  # noqa: E402
from domovoi.friend_houses import plugin_mail as pm  # noqa: E402
from domovoi.plugins_runtime import isolated as iso  # noqa: E402
from domovoi.sdk.friend_houses import FriendHousesAPI  # noqa: E402
from domovoi.tests.fh_plugin_mail_kit import (  # noqa: E402,F401  (fixtures)
    EPOCH_F, add_friend, fake_docker, frame, house, inbound, q, settle,
)
from domovoi.tests.friend_houses_testkit import no_tasks_left_behind  # noqa: E402,F401

from domovoi_isolated_games import decode  # noqa: E402
from domovoi_plugin_games.hub import Hub  # noqa: E402
from domovoi_plugin_games.link import contract as c  # noqa: E402
from domovoi_plugin_games.link.fh import FriendHousesTransport  # noqa: E402
from domovoi_plugin_games.link import pictures as pix  # noqa: E402
from domovoi_plugin_games.link.link import Link  # noqa: E402

sys.path.insert(0, str(Path(__file__).parents[2] / "cards"))
from domovoi_plugin_cards.games import CardGames  # noqa: E402

from sketch_game import SketchGames  # noqa: E402  (a test-only picture game)


def our_decoder(rid, kind, meta, payload):
    """The kit's decoder process, answering with OUR decoder's result (and
    with core's own image helper for a picture)."""
    if kind == iso.KIND_IMAGE:
        from domovoi import image_safety
        sys.modules.setdefault("domovoi_image_safety", image_safety)   # its name in the container
        from domovoi.plugins_runtime import isolated_helper
        w, h, ch, px = isolated_helper.decode_pixels(payload)
        return frame(rid, iso.STATUS_PIXELS, struct.pack(">HHB", w, h, ch) + px)
    try:
        value = decode.main(payload, meta)
    except Exception as e:  # noqa: BLE001 — a refusal
        return frame(rid, 1, str(e).encode())
    return frame(rid, 0, json.dumps(value).encode())


@pytest.fixture
async def games(house, tmp_path, monkeypatch):
    """The home house running the real games hub + link on core's API,
    with Friend Houses up (the sender's gate open; core's own routing tests
    do the same) and the sender not dialling out (we read the outbox)."""
    from domovoi.friend_houses import plugin_sender as ps

    monkeypatch.setattr(ps, "gate_open", lambda: True)
    monkeypatch.setattr(ps, "wake", lambda friend_id: None)
    api = FriendHousesAPI("games", permitted=True)       # replaces the kit's recorder
    hub = Hub(lambda: CardGames().game_types() + SketchGames().game_types(), rng=random.Random(3))
    link = Link(hub, FriendHousesTransport(api))
    hub.attach_link(link)
    api.on_mail(link.on_mail, c.SCHEMA, images=True)      # core compiles our schema here
    house.pool.answer = our_decoder
    house.pool.set_schema(c.SCHEMA)
    friend = await add_friend(tmp=tmp_path, caps=True)
    fid = house.keys.plugin_house_id("games", friend.house_key)
    yield hub, link, friend, fid
    api.teardown()


async def receive(house, friend, msg: dict, seq: int, link=None):
    event, _ = inbound(friend, house.keys, c.encode({"v": 1, **msg}), seq=seq)
    assert await pm.store_mail(event) == "stored"
    await settle()
    if link is not None:
        await link.drain()          # what the hub sent in answer has gone out


async def outbox() -> list[dict]:
    rows = await q("SELECT payload FROM friend_houses_plugin_outbox WHERE slug = 'games' "
                   "AND kind = :k ORDER BY id", k=fe.PLUGIN_BODY_VERSION)
    return [decode.main(bytes(r[0]), {}) for r in rows]


async def test_a_friends_hello_and_invite_reach_the_hub_and_we_join(house, games):
    hub, link, friend, fid = games
    await link.refresh_friends()
    assert [f["house_id"] for f in link.friends] == [fid] and link.friends[0]["has_plugin"]
    await link.drain()
    assert any(m["t"] == "hello" for m in await outbox())     # we said hello through core

    await receive(house, friend, {"t": "hello", "proto": [c.PROTO],
                                  "games": {"countdown": 1, "gofish": 1, "spades": 1}}, 1, link)
    assert link.can_play(fid, "countdown") is None

    conn = hub.connect()
    hub.receive(conn, {"t": "hello", "profile": {"id": "p-sam-00001", "name": "Sam"}})
    await receive(house, friend, {"t": "invite", "invite": "a1b2c3d4e5f60718", "room": "QSPH",
                                  "game": "countdown", "game_v": 1, "game_name": "Countdown",
                                  "host_name": "Alex", "seats": 3, "expires": 4_000_000_000}, 2)
    invites = [m for m in _drain(conn) if m["t"] == "invites"][-1]["invites"]
    assert invites[0]["host_name"] == "Alex" and invites[0]["house"] == fid

    hub.receive(conn, {"t": "accept_invite", "house": fid, "invite": "a1b2c3d4e5f60718"})
    await link.drain()
    joins = [m for m in await outbox() if m["t"] == "join"]
    assert joins and joins[-1]["player"] == {"id": "p-sam-00001", "name": "Sam", "color": "#888888"}

    # The host answers with the table and Sam's own view.
    me = f"{'f' * 32}|p-sam-00001"
    await receive(house, friend, {"t": "room", "room": "QSPH", "n": 1, "info": {
        "game": {"id": "countdown", "name": "Countdown", "plugin": "cards", "min_players": 2,
                 "max_players": 8, "online": True},
        "host": "p-alex-0001", "state": "playing", "players": [
            {"id": "p-alex-0001", "name": "Alex", "connected": True},
            {"id": me, "name": "Sam", "connected": True, "mine": True}]}}, 3)
    await receive(house, friend, {"t": "view", "room": "QSPH", "player": "p-sam-00001", "n": 2,
                                  "view": {"game": "countdown", "turn": "p-alex-0001", "you": me}}, 4)
    msgs = _drain(conn)
    room = [m for m in msgs if m["t"] == "room"][-1]["room"]
    assert room["me"] == me and room["remote"] and [p["name"] for p in room["players"]] == ["Alex", "Sam"]
    assert [m for m in msgs if m["t"] == "view"][-1]["view"]["you"] == me

    hub.receive(conn, {"t": "act", "kind": "draw"})
    await link.drain()
    acts = [m for m in await outbox() if m["t"] == "act"]
    assert acts[-1] == {"v": 1, "t": "act", "room": "QSPH", "player": "p-sam-00001",
                        "payload": {"kind": "draw"}}


async def test_core_refuses_mail_our_schema_doesnt_allow(house, games):
    hub, link, friend, fid = games
    event, _ = inbound(friend, house.keys, c.encode({"v": 1, "t": "resync", "room": "QSPH"})[:1]
                       + b'{"v":1,"t":"resync","room":"QSPH","sneaky":1}', seq=1)
    await pm.store_mail(event)
    await settle()
    assert link._seen == {}                                   # never reached the hub


def _drain(conn) -> list[dict]:
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out



def _webp(color: str) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, "WEBP")
    return buf.getvalue()


async def test_a_friends_drawing_arrives_as_cores_png_and_ours_leaves_as_image_mail(house, games):
    """A game's pictures through core (the test-only Sketch game): the
    friend's WebP becomes this house's own PNG before the link sees it; a
    view holding our player's picture goes out as an image mail plus a view
    that only refers to it."""
    hub, link, friend, fid = games
    alex = hub.connect()
    hub.receive(alex, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}})
    hub.receive(alex, {"t": "create", "game": "sketch"})
    room = next(iter(hub.rooms.values()))
    rid = f"{fid}|p-sam-00001"
    hub.remote_join(room.code, rid, "Sam", "#3d7fd9")
    assert rid in room.seats

    raw = _webp("#3d7fd9")
    ref = pix.ref_of("data:image/webp;base64," + base64.b64encode(raw).decode())
    env = fe.plugin_mail(friend, to=house.keys.house_key, slug="games",
                         payload=fe.image_payload(pix.tag_for(room.code, ref), raw), ttl_s=600,
                         epoch=EPOCH_F, seq=1, sent_at=int(time.time()), version=fe.PLUGIN_BODY_IMAGE)
    event = {"event": "plugin_mail", "house": friend.house_key.hex(), "envelope": env.to_bytes().hex(),
             "hello_epoch": EPOCH_F.hex()}
    assert await pm.store_mail(event) == "stored"
    await settle()
    got = link.pic_in[(fid, room.code)][ref]
    assert got.png.startswith(iso.PNG_MAGIC) and raw not in got.png and (got.width, got.height) == (64, 48)

    # Our side: a view with Alex's drawing, for Sam's house.
    mine = "data:image/webp;base64," + base64.b64encode(_webp("#e0563b")).decode()
    link.forward(rid, {"t": "view", "view": {"game": "sketch", "gallery": [{"picture": mine}]}}, room)
    await link.drain()
    rows = await q("SELECT kind, payload FROM friend_houses_plugin_outbox WHERE slug = 'games' ORDER BY id")
    images = [fe.split_image_payload(bytes(p)) for k, p in rows if k == fe.PLUGIN_BODY_IMAGE]
    assert [t for t, _ in images] == [pix.tag_for(room.code, pix.ref_of(mine))]
    # Core sends our WebP as its own metadata-free PNG of the same picture.
    from PIL import Image
    sent = Image.open(io.BytesIO(images[0][1]))
    assert images[0][1].startswith(iso.PNG_MAGIC) and sent.size == (64, 48)
    src = Image.open(io.BytesIO(_webp("#e0563b"))).convert("RGB")
    assert sent.convert("RGB").tobytes() == src.tobytes()          # lossless: the same pixels
    views = [m for m in await outbox() if m["t"] == "view"]
    assert views[-1]["view"]["gallery"] == [{"picture": pix.PREFIX + pix.ref_of(mine)}]
