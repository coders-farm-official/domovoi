"""Play Online between two houses' games hubs, over an in-memory wire that
treats every mail the way core does (SDK 1.19): the real decoder
(domovoi_isolated_games.decode), core's own schema check
(domovoi.plugins_runtime.isolated) and core's own FriendText wrapping
(domovoi.friend_houses.plugin_mail.wrap), with replace_key, in-order
delivery and the 16 KiB limit."""

from __future__ import annotations

import random
import sys
import zlib
from pathlib import Path

import pytest

from domovoi import image_safety
from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses.plugin_mail import wrap
from domovoi.plugins_runtime import isolated as iso
from domovoi.sdk.friend_houses import FriendImage, FriendText
from domovoi_isolated_games import decode
from domovoi_plugin_games.hub import Hub
from domovoi_plugin_games.link import contract as c
from domovoi_plugin_games.link.link import Link, split_remote

sys.path.insert(0, str(Path(__file__).parents[2] / "cards"))
from domovoi_plugin_cards.games import CardGames  # noqa: E402


SCHEMA = iso.compile_schema(c.SCHEMA)
HA, HB = "a" * 32, "b" * 32        # core's per-plugin house ids are 32 hex


class End:
    """One house's side of the wire: what core's sdk.friend_houses does."""

    def __init__(self, me_as_seen_by_peer: str, friends: list[dict]):
        self.as_seen = me_as_seen_by_peer
        self.friends_list = friends
        self.peer: End | None = None
        self.link: Link | None = None
        self.queue: list[dict] = []        # mail on its way to the peer
        self.received: list[dict] = []     # decoded values that reached this house
        self.refused: list[str] = []
        self._ids = 0

    async def friends(self):
        return list(self.friends_list)

    async def send(self, house_id, payload, *, ttl_s, replace_key=None):
        assert isinstance(payload, bytes) and 1 <= len(payload) <= c.PAYLOAD_MAX
        assert 30 <= ttl_s <= 259_200
        if replace_key is not None:
            self.queue = [m for m in self.queue if m["key"] != replace_key]
        self._ids += 1
        self.queue.append({"key": replace_key, "payload": payload, "id": f"{self.as_seen}-{self._ids}"})
        return f"mail-{self._ids}"

    async def send_image(self, house_id, image, *, tag, ttl_s):
        """Core's send_image: its compact PNG, fitted to the mail."""
        from domovoi.plugins_runtime import png_compact
        core_png = isinstance(image, FriendImage)
        raw = image.png if core_png else bytes(image)
        try:
            raw = png_compact.mail_png(raw, c.PAYLOAD_MAX - 1 - len(tag), core_png=core_png)
        except png_compact.TooBig as e:
            raise TooLarge(str(e)) from None
        payload = fe.image_payload(tag, raw)
        assert len(payload) <= c.PAYLOAD_MAX
        assert 30 <= ttl_s <= 259_200
        self._ids += 1
        self.queue.append({"key": None, "image": (tag, raw), "id": f"{self.as_seen}-{self._ids}"})
        return f"mail-{self._ids}"

    async def deliver(self) -> int:
        """Hand everything queued to the peer: decode, check, wrap."""
        n = 0
        while self.queue:
            m = self.queue.pop(0)
            n += 1
            if "image" in m:                 # core's image helper, then core's own PNG
                tag, raw = m["image"]
                w, h, ch, px = core_pixels(raw)
                self.peer.received.append({"t": "<image>", "tag": tag})
                await self.peer.link.on_mail(self.as_seen, m["id"], n,
                                             FriendImage(iso.encode_png(w, h, ch, px), w, h, FriendText(tag)))
                continue
            try:
                value = decode.main(m["payload"], {})
            except Exception as e:  # noqa: BLE001 — the decoder refused
                self.peer.refused.append(f"decoder: {e}")
                continue
            problem = iso.schema_problem(value, SCHEMA)
            if problem:
                self.peer.refused.append(f"schema: {problem}")
                continue
            self.peer.received.append(value)
            await self.peer.link.on_mail(self.as_seen, m["id"], n, wrap(value))
        return n


class TooLarge(Exception):
    """What sdk.friend_houses raises (matched by name, as the link does)."""


def core_pixels(raw: bytes):
    """What the decode-only container's image helper answers (core's own
    code: it imports the safety module under its container name)."""
    sys.modules.setdefault("domovoi_image_safety", image_safety)
    from domovoi.plugins_runtime import isolated_helper
    return isolated_helper.decode_pixels(raw)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class House:
    def __init__(self, end: End, types=None):
        self.clock = Clock()
        self.hub = Hub(types or (lambda: CardGames().game_types()), rng=random.Random(7), clock=self.clock)
        self.end = end
        self.link = Link(self.hub, end, clock=self.clock)
        end.link = self.link
        self.hub.attach_link(self.link)

    def player(self, pid: str, name: str):
        conn = self.hub.connect()
        self.hub.receive(conn, {"t": "hello", "profile": {"id": pid, "name": name, "color": "#3d7fd9"}})
        return conn


def drain(conn) -> list[dict]:
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out


def last(conn, t):
    msgs = [m for m in drain(conn) if m["t"] == t]
    assert msgs, f"no {t!r}"
    return msgs[-1]


async def pump(a: House, b: House):
    """Deliver mail both ways until both are quiet."""
    for _ in range(20):
        await a.link.drain()
        await b.link.drain()
        moved = await a.end.deliver() + await b.end.deliver()
        await a.link.drain()
        await b.link.drain()
        if not moved and not a.end.queue and not b.end.queue:
            return
    raise AssertionError("mail kept flowing")


@pytest.fixture
async def houses():
    ea = End(HA, [{"house_id": HB, "name": "Sam's House", "online": True, "has_plugin": True}])
    eb = End(HB, [{"house_id": HA, "name": "Alex's House", "online": True, "has_plugin": True}])
    ea.peer, eb.peer = eb, ea
    a, b = House(ea), House(eb)
    await a.link.refresh_friends()
    await b.link.refresh_friends()
    await pump(a, b)
    return a, b


async def table(a: House, b: House, game="countdown"):
    alex, sam = a.player("p-alex-0001", "Alex"), b.player("p-sam-00001", "Sam")
    a.hub.receive(alex, {"t": "create", "game": game})
    a.hub.receive(alex, {"t": "invite", "house": HB})
    assert last(alex, "invited")["house"] == HB
    await pump(a, b)
    inv = last(sam, "invites")["invites"]
    assert len(inv) == 1 and inv[0]["host_name"] == "Alex" and inv[0]["house_name"] == "Alex's House"
    b.hub.receive(sam, {"t": "accept_invite", "house": inv[0]["house"], "invite": inv[0]["invite"]})
    await pump(a, b)
    return alex, sam


async def test_hellos_agree_on_games(houses):
    a, b = houses
    assert a.link.can_play(HB, "spades") is None
    assert b.link.can_play(HA, "countdown") is None
    fv = {f["house"]: f for f in a.link.friends_view()}
    assert fv[HB]["games"] == {"countdown": True, "gofish": True, "spades": True, "euchre": True}


async def test_a_friend_joins_and_both_play(houses):
    a, b = houses
    alex, sam = await table(a, b)
    room_b = last(sam, "room")["room"]
    assert room_b["remote"] and room_b["me"] == HB + "|p-sam-00001"
    assert [p["name"] for p in room_b["players"]] == ["Alex", "Sam"]
    assert room_b["host"] == room_b["players"][0]["id"] != "p-alex-0001"   # Alex by his seat id
    room_a = last(alex, "room")["room"]
    seat_ids = a.hub.rooms[room_a["code"]].seat_ids
    # Sam by his seat id at Alex's house, with the house he sits for (the invite list).
    assert [p["id"] for p in room_a["players"]] == ["p-alex-0001", seat_ids[HB + "|p-sam-00001"]]
    assert room_a["players"][1]["house"] == HB

    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    view_b = last(sam, "view")["view"]
    assert view_b["game"] == "countdown" and view_b["you"] == HB + "|p-sam-00001"

    session = a.hub.rooms[room_a["code"]].session
    for _ in range(60):                                     # play turns from both houses
        if session.finished:
            break
        g = session.game
        who = g.current.id
        if g.phase == "round_over":
            a.hub.receive(alex, {"t": "act", "kind": "next_round"})
        elif g.phase == "place_king":
            move = {"t": "act", "kind": "place_king", "slot": g.current.face_down()[0]}
            (a.hub.receive(alex, move) if who == "p-alex-0001" else b.hub.receive(sam, move))
        else:
            (a.hub.receive(alex, {"t": "act", "kind": "draw"}) if who == "p-alex-0001"
             else b.hub.receive(sam, {"t": "act", "kind": "draw"}))
        await pump(a, b)
    assert session.game.round >= 2 or session.finished
    # Sam's house only ever got Sam's views, and never a refused mail.
    views = [m for m in b.end.received if m["t"] == "view"]
    assert views and all(m["player"] == "p-sam-00001" for m in views)
    # ... and never Alex's profile id: he is a seat id there.
    assert "p-alex-0001" not in repr(b.end.received)
    assert not a.end.refused and not b.end.refused


async def test_out_of_turn_is_an_error_for_that_player(houses):
    a, b = houses
    alex, sam = await table(a, b)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    drain(sam)
    b.hub.receive(sam, {"t": "act", "kind": "draw"})        # Alex opens
    await pump(a, b)
    assert last(sam, "error")["message"] == "it is not your turn"


async def test_the_guest_cannot_start_or_change_options(houses):
    a, b = houses
    alex, sam = await table(a, b)
    b.hub.receive(sam, {"t": "start"})
    assert "only the host" in last(sam, "error")["message"]


async def test_the_host_leaving_ends_the_table_for_the_guest(houses):
    a, b = houses
    alex, sam = await table(a, b)
    a.hub.receive(alex, {"t": "leave"})
    await pump(a, b)
    msgs = drain(sam)
    assert {"t": "left"} in msgs
    assert any(m["t"] == "error" and "closed" in m["message"] for m in msgs)
    assert not a.hub.rooms and "p-sam-00001" not in b.link.remote_seats


async def test_the_guest_leaving_frees_the_seat(houses):
    a, b = houses
    alex, sam = await table(a, b)
    b.hub.receive(sam, {"t": "leave"})
    await pump(a, b)
    room = last(alex, "room")["room"]
    assert [p["name"] for p in room["players"]] == ["Alex"]
    assert HB + "|p-sam-00001" not in a.hub.profiles


async def test_a_late_move_for_a_gone_table_gets_bye(houses):
    a, b = houses
    alex, sam = await table(a, b)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    code = b.link.remote_seats["p-sam-00001"][1]
    a.hub._close_room(a.hub.rooms[code])                     # the table vanished at the host
    a.end.queue.clear()                                       # (and its bye was lost)
    b.hub.receive(sam, {"t": "act", "kind": "draw"})
    await pump(a, b)
    assert {"t": "left"} in drain(sam)


async def test_versions_that_differ_are_named(houses):
    a, b = houses
    a.link.peers[HB]["games"]["spades"] = 99      # not ours
    assert "different versions" in a.link.can_play(HB, "spades")
    a.link.peers[HB]["proto"] = [1]               # a house from before 128-bit seeds
    assert "different version" in a.link.can_play(HB, "countdown")
    a.link.friends[0]["has_plugin"] = False
    assert "hasn't turned games on" in a.link.can_play(HB, "countdown")
    alex = a.player("p-alex-0001", "Alex")
    a.hub.receive(alex, {"t": "create", "game": "countdown"})
    a.hub.receive(alex, {"t": "invite", "house": HB})
    assert "hasn't turned games on" in last(alex, "error")["message"]


async def test_a_repeated_mail_is_ignored_and_old_views_dropped(houses):
    a, b = houses
    alex, sam = await table(a, b)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    code = b.link.remote_seats["p-sam-00001"][1]
    newest = b.link._last_n[("view", HA, code, "p-sam-00001")]
    old = {"v": 1, "t": "view", "room": code, "player": "p-sam-00001", "n": newest - 1, "view": {"x": 1}}
    drain(sam)
    await b.link.on_mail(HA, "m-old", 1, wrap(old))
    assert drain(sam) == []
    same = {**old, "n": newest + 1}
    await b.link.on_mail(HA, "m-1", 2, wrap(same))
    await b.link.on_mail(HA, "m-1", 2, wrap(same))     # at least once: the repeat does nothing
    assert len([m for m in drain(sam) if m["t"] == "view"]) == 1


async def test_friend_strings_arrive_as_friend_text_and_stay_text(houses):
    a, b = houses
    alex, sam = await table(a, b)
    from domovoi.sdk import FriendText

    raw = [m for m in b.end.received if m["t"] == "room"][-1]
    wrapped = wrap(raw)
    assert isinstance(wrapped["info"]["players"][0]["name"], FriendText)
    assert str(wrapped["info"]["players"][0]["name"]) == "[text from a friend house]"
    assert c.plain(wrapped)["info"]["players"][0]["name"] == "Alex"


# ── the decoder and the schema on their own ──────────────────────────────
def test_the_decoder_refuses_bad_mail():
    good = c.encode({"v": 1, "t": "resync", "room": "ABCD"})
    assert decode.main(good, {})["t"] == "resync"
    for bad in (b"", b"x{}", b"j[1]", b'j{"v":2,"t":"resync"}', b'j{"v":1,"t":"evil"}',
                b'j{"v":1,"t":"resync","n":NaN}'):
        with pytest.raises(Exception):
            decode.main(bad, {})
    bomb = b"z" + zlib.compress(b'{"v":1,"t":"resync","room":"' + b"A" * 200_000 + b'"}')
    assert len(bomb) < c.PAYLOAD_MAX
    with pytest.raises(ValueError, match="too large"):
        decode.main(bomb, {})


def test_the_schema_pins_the_envelope():
    assert iso.schema_problem({"v": 1, "t": "resync", "room": "ABCD"}, SCHEMA) is None
    assert iso.schema_problem({"v": 1, "t": "resync", "room": "ABCD", "extra": 1}, SCHEMA)
    assert iso.schema_problem({"v": 1, "t": "join", "invite": "x" * 16, "player": {"id": "p"}}, SCHEMA)
    assert iso.schema_problem({"v": 1, "t": "act", "room": "ABCD", "player": "p", "payload": {"kind": "draw"}},
                              SCHEMA) is None


def test_encode_refuses_what_wont_fit():
    rng = random.Random(1)
    noise = "".join(rng.choice("abcdefghij0123456789") for _ in range(40_000))
    with pytest.raises(c.TooLarge):
        c.encode({"v": 1, "t": "view", "room": "ABCD", "player": "p", "n": 1, "view": {"blob": noise}})


def test_remote_ids_split():
    assert split_remote(HB + "|p-sam") == (HB, "p-sam")


# ── phase 3: fair deals, turn timers, a quiet host ─────────────────────────
async def test_the_deal_is_agreed_and_checked_after_the_game(houses):
    a, b = houses
    alex, sam = await table(a, b, game="spades")
    a.hub.receive(alex, {"t": "start"})
    assert "shuffling" in last(alex, "notice")["message"]
    await pump(a, b)                                     # commit → reveal → deal
    code = next(iter(a.hub.rooms))
    room = a.hub.rooms[code]
    assert room.session is not None and room.deal and len(room.deal["secrets"]) == 1
    commits = [m for m in b.end.received if m["t"] == "seed_commit"]
    assert len(commits) == 1
    drain(sam)
    a.link.reveal_deal(room)                             # as at the game's end
    await pump(a, b)
    check = last(sam, "deal_check")
    assert check["ok"] is True and "fairly" in check["message"]


async def test_a_host_that_reveals_another_secret_is_caught(houses):
    a, b = houses
    alex, sam = await table(a, b, game="spades")
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    room = next(iter(a.hub.rooms.values()))
    room.deal["secret"] = bytes(32)                      # not the one it committed to
    drain(sam)
    a.link.reveal_deal(room)
    await pump(a, b)
    assert last(sam, "deal_check")["ok"] is False


async def test_a_guest_that_never_answers_doesnt_block_the_deal(houses):
    a, b = houses
    alex, sam = await table(a, b)
    a.hub.receive(alex, {"t": "start"})
    await a.link.drain()
    await a.end.deliver()                                # B gets the commit…
    await b.link.drain()
    b.end.queue.clear()                                  # …and its answer is lost
    room = next(iter(a.hub.rooms.values()))
    assert room.session is None
    a.clock.t += 21
    a.hub.tick()
    assert room.session is not None and room.deal["secrets"] == []


async def test_a_quiet_friend_gets_a_computer_player_and_can_take_the_seat_back(houses):
    a, b = houses
    alex, sam = await table(a, b, game="gofish")
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    room = next(iter(a.hub.rooms.values()))
    eng = room.session.engine
    sam_id = HB + "|p-sam-00001"
    eng.turn = next(i for i, x in enumerate(eng.seats) if x.id == sam_id)   # Sam's move
    a.hub.tick()
    assert sam_id not in room.afk                        # not yet
    a.clock.t += 91
    a.hub.tick()
    assert sam_id in room.afk and next(x for x in eng.seats if x.id == sam_id).bot
    await pump(a, b)
    assert "computer player" in last(sam, "error")["message"]
    a.hub.remote_act(sam_id, room.code, {"kind": "ask"})   # any move: the seat comes back
    assert sam_id not in room.afk and not next(x for x in eng.seats if x.id == sam_id).bot


async def test_guests_hear_when_the_host_goes_quiet(houses):
    a, b = houses
    alex, sam = await table(a, b)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    drain(sam)
    b.clock.t += 16 * 60
    b.hub.tick()
    assert "hasn't answered" in last(sam, "error")["message"]
    b.hub.tick()
    assert not [m for m in drain(sam) if m["t"] == "error"]     # said once


async def test_a_send_the_database_refused_is_retried_and_an_sdk_refusal_is_not(houses, monkeypatch):
    """Core's store_mail and send can deadlock when mail arrives while we
    send (lock order: reported to core). A send that fails that way is
    tried again; one the SDK refused (NotAllowed, RateLimited…) is not."""
    from domovoi_plugin_games.link import link as L

    a, b = houses
    monkeypatch.setattr(L, "SEND_RETRY_PAUSES", (0.0, 0.0, 0.0))
    real, calls = a.end.send, []

    class DBError(Exception):
        pass

    class RateLimited(Exception):
        pass

    async def flaky(house_id, payload, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise DBError("deadlock detected")
        return await real(house_id, payload, **kw)

    a.end.send = flaky
    a.link.send(HB, {"t": "resync", "room": "ABCD"})
    await a.link.drain()
    assert len(calls) == 2 and len(a.end.queue) == 1        # it went on the second try

    async def refused(house_id, payload, **kw):
        calls.append(1)
        raise RateLimited()

    a.end.send, calls[:] = refused, []
    a.link.send(HB, {"t": "resync", "room": "ABCD"})
    await a.link.drain()
    assert len(calls) == 1                                   # not hammered
