"""Pictures at a friend-house table: they travel as image mail through the
same in-memory wire as test_online (core's image helper and core's own
PNG), and moves and views carry references to them.

Played with the test-only Sketch game (sketch_game.py), so the hub's
picture path is covered with no drawing game installed. Draw Battle's own
run through it lives in the draw plugin's tests.
"""

from __future__ import annotations

import base64
import io
import random

import pytest
from PIL import Image

from domovoi_plugin_games.hub import Hub
from domovoi_plugin_games.link import pictures as pix

from sketch_game import SketchGames
from test_online import HA, HB, End, House, drain, last, pump

HC = "c" * 32
SAM = HB + "|p-sam-00001"
KIM = HB + "|p-kim-00001"


def types():
    return SketchGames().game_types()


def drawing(color: str, fmt: str = "WEBP", size=(160, 120)) -> str:
    im = Image.new("RGB", size, "white")
    for x in range(20, 140):
        for y in range(40, 60):
            im.putpixel((x, y), Image.new("RGB", (1, 1), color).getpixel((0, 0)))
    buf = io.BytesIO()
    im.save(buf, fmt)
    return f"data:image/{fmt.lower()};base64," + base64.b64encode(buf.getvalue()).decode()


@pytest.fixture
async def houses():
    ea = End(HA, [{"house_id": HB, "name": "Sam's House", "online": True, "has_plugin": True},
                  {"house_id": HC, "name": "Kit's House", "online": True, "has_plugin": True}])
    eb = End(HB, [{"house_id": HA, "name": "Alex's House", "online": True, "has_plugin": True}])
    ea.peer, eb.peer = eb, ea
    a, b = House(ea, types), House(eb, types)
    await a.link.refresh_friends()
    await b.link.refresh_friends()
    await pump(a, b)
    return a, b


async def sketch_table(a: House, b: House):
    alex = a.player("p-alex-0001", "Alex")
    sam, kim = b.player("p-sam-00001", "Sam"), b.player("p-kim-00001", "Kim")
    a.hub.receive(alex, {"t": "create", "game": "sketch"})
    a.hub.receive(alex, {"t": "invite", "house": HB})
    await pump(a, b)
    inv = last(sam, "invites")["invites"][0]
    for p in (sam, kim):
        b.hub.receive(p, {"t": "accept_invite", "house": HA, "invite": inv["invite"]})
    await pump(a, b)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    room = next(iter(a.hub.rooms.values()))
    return alex, sam, kim, room


async def test_pictures_cross_as_image_mail_and_come_back_as_references(houses):
    a, b = houses
    alex, sam, kim, room = await sketch_table(a, b)
    game = room.session
    pics = {"p-alex-0001": drawing("#e0563b"), "p-sam-00001": drawing("#3d7fd9"),
            "p-kim-00001": drawing("#4fae5b", "PNG")}
    a.hub.receive(alex, {"t": "act", "kind": "picture", "data": pics["p-alex-0001"], "title": "red"})
    b.hub.receive(sam, {"t": "act", "kind": "picture", "data": pics["p-sam-00001"], "title": "blue"})
    await pump(a, b)
    b.hub.receive(kim, {"t": "act", "kind": "picture", "data": pics["p-kim-00001"], "title": "green"})
    await pump(a, b)

    # The host holds the friend's pictures as ITS core's PNGs, never their bytes.
    sams = game.picture_of(SAM)
    assert sams.startswith("data:image/png;base64,") and sams != pics["p-sam-00001"]
    assert game.pictures[SAM]["title"] == "blue"
    # Mail carried references only; Sam's house got Alex's picture once, as
    # an image, and never its own two back.
    assert all("data:image" not in repr(m) for m in a.end.received + b.end.received if m["t"] != "<image>")
    assert len([m for m in a.end.received if m["t"] == "<image>"]) == 2

    a.hub.receive(alex, {"t": "act", "kind": "end"})
    await pump(a, b)
    view = last(sam, "view")["view"]
    assert view["phase"] == "done" and len(view["gallery"]) == 3
    gallery = {e["artist"]: e["picture"] for e in view["gallery"]}
    assert gallery[SAM] == pics["p-sam-00001"]                          # its own, kept at home
    assert gallery[KIM] == pics["p-kim-00001"]
    # Alex is named by his seat id at Sam's house (R7-KINFIELD-4).
    alex_seat = room.seat_ids["p-alex-0001"]
    assert gallery[alex_seat].startswith("data:image/png;base64,")  # Sam's core's PNG
    assert "p-alex-0001" not in repr(b.end.received)
    assert [m for m in b.end.received if m["t"] == "<image>"] == [
        {"t": "<image>", "tag": pix.tag_for(room.code, pix.ref_of(pics["p-alex-0001"]))}]
    assert not a.end.refused and not b.end.refused


async def test_a_move_waits_for_its_picture(houses):
    a, b = houses
    alex, sam, kim, room = await sketch_table(a, b)
    b.hub.receive(sam, {"t": "act", "kind": "picture", "data": drawing("#3d7fd9"), "title": ""})
    await b.link.drain()
    q = b.end.queue
    assert [("image" in m) for m in q] == [True, False]
    q.reverse()                                       # the move arrives first
    await b.end.deliver()
    await a.link.drain()
    assert room.session.picture_of(SAM) is not None
    assert len(a.link.parked) == 0


async def test_a_picture_that_never_comes_is_dropped_and_said(houses):
    a, b = houses
    alex, sam, kim, room = await sketch_table(a, b)
    b.hub.receive(sam, {"t": "act", "kind": "picture", "data": drawing("#3d7fd9"), "title": ""})
    await b.link.drain()
    b.end.queue = [m for m in b.end.queue if "image" not in m]      # lost on the way
    await pump(a, b)
    assert len(a.link.parked) == 1
    a.clock.t += 61
    a.hub.tick()
    await pump(a, b)
    assert a.link.parked == []
    assert "didn't reach" in last(sam, "error")["message"]


async def test_a_big_picture_is_fitted_by_core_and_arrives(houses):
    a, b = houses
    alex, sam, kim, room = await sketch_table(a, b)
    noisy = Image.frombytes("RGB", (640, 480), random.Random(1).randbytes(640 * 480 * 3))
    buf = io.BytesIO()
    noisy.save(buf, "PNG")
    big = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    assert len(buf.getvalue()) > 16 * 1024 * 50
    b.hub.receive(sam, {"t": "act", "kind": "picture", "data": big, "title": ""})
    await pump(a, b)
    got = room.session.picture_of(SAM)
    assert got and got.startswith("data:image/png;base64,")
    w, h = Image.open(io.BytesIO(base64.b64decode(got.split(",", 1)[1]))).size
    assert w / h == 640 / 480 and w <= 768        # core scaled it to fit, keeping its shape


async def test_a_picture_over_a_megabyte_is_refused_at_home(houses):
    a, b = houses
    alex, sam, kim, room = await sketch_table(a, b)
    huge = "data:image/png;base64," + base64.b64encode(b"\x89PNG" + bytes(pix.SOURCE_MAX)).decode()
    b.hub.receive(sam, {"t": "act", "kind": "picture", "data": huge, "title": ""})
    assert "too big" in last(sam, "error")["message"]
    assert b.end.queue == []


async def test_a_friends_picture_is_passed_on_to_a_third_house(houses):
    """Core fits a FriendImage passed on into an image mail, so a picture
    game takes any number of friend houses."""
    a, b = houses
    alex, sam, kim, room = await sketch_table(a, b)
    im = Image.new("RGB", (640, 480), "white")
    from PIL import ImageDraw
    d = ImageDraw.Draw(im)
    rng = random.Random(4)
    for i in range(40):
        d.line([(rng.randrange(640), rng.randrange(480)) for _ in range(5)],
               fill=["#1d1d1f", "#e0563b", "#3d7fd9", "#4fae5b"][i % 4], width=[4, 8, 16][i % 3])
    buf = io.BytesIO()
    im.save(buf, "PNG")
    b.hub.receive(sam, {"t": "act", "kind": "picture", "title": "",
                        "data": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()})
    await pump(a, b)
    sams = room.session.picture_of(SAM)
    a.end.queue.clear()
    view = a.link._pictures_out(HC, room.code, {"gallery": [{"picture": sams}]}, 600)
    await a.link.drain()
    (mail,) = a.end.queue                         # one image mail, for the third house
    tag, png = mail["image"]
    assert len(png) + len(tag) + 1 <= 16 * 1024
    assert view == {"gallery": [{"picture": pix.PREFIX + pix.ref_of(sams)}]}
    held = Image.open(io.BytesIO(base64.b64decode(sams.split(",", 1)[1]))).convert("RGB")
    sent = Image.open(io.BytesIO(png)).convert("RGB")
    if sent.size == held.size:                    # it fitted lossless: pixel for pixel
        assert sent.tobytes() == held.tobytes()


async def test_a_live_only_game_takes_more_friend_houses_but_not_by_mail(houses):
    a, b = houses
    alex, sam, kim, room = await sketch_table(a, b)
    assert a.hub.house_fits(room, HB) and a.hub.house_fits(room, HC)
    lone = Hub(types)
    c = lone.connect()
    lone.receive(c, {"t": "hello", "profile": {"id": "p-lone-0001", "name": "Lone"}})
    drain(c)
    lone.receive(c, {"t": "create", "game": "sketch", "mode": "mail"})
    assert "by mail" in last(c, "error")["message"]
    sketch = next(g for g in lone.game_types().values() if g.id == "sketch")
    assert Hub.describe(sketch)["by_mail"] is False and Hub.describe(sketch)["max_friend_houses"] is None
