"""Seat ids across Games versions (0.1.14 with 0.1.13, both ways).

Seat ids are the HOST's business: it names every seat but the receiving
house's own players by one, and turns a seat id in a move back into the
player id. Nothing on the wire changed shape (contract v1: a seat id is a
RID-sized string where a player id was), so:

* a 0.1.14 host with a 0.1.13 guest: the guest finds its own players by
  their own ids ("<house>|<id>", ``mine``) as before, its page names the
  other seats by the ids the host's room info and views use, and its moves
  name seats by those seat ids, which the host maps back. A move naming a
  seat by its profile id (a view the guest kept from before the host
  updated) is accepted too: a host takes a player id wherever it takes a
  seat id;
* a 0.1.13 host with a 0.1.14 guest: the host sends every id as it is
  (no seat ids anywhere) and the guest's page and moves use them as
  0.1.13 pages did.

The 0.1.13 host is this hub with seat ids switched off (it then sends
exactly 0.1.13's shapes); the 0.1.13 guest is this link (its guest side is
unchanged apart from dropping unknown icons) driven the way a 0.1.13 page
drives it: ids taken from the views it was sent.
"""

from __future__ import annotations

import pytest

from test_online import HA, HB, House, drain, pump, End

ALEX, SAM = "p-alex-0001", "p-sam-00001"
SAM_R = HB + "|" + SAM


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


def old_host(house: House) -> None:
    """Games 0.1.13 as a host: every id as it is."""
    house.hub._names_for = lambda room, viewer=None, house=None: {}
    house.hub.unshown = lambda room, payload: payload


async def gofish_table(a: House, b: House, mode: str):
    alex, sam = a.player(ALEX, "Alex"), b.player(SAM, "Sam")
    a.hub.receive(alex, {"t": "create", "game": "gofish", "mode": mode, "options": {"bots": 0}})
    a.hub.receive(alex, {"t": "invite", "house": HB})
    await pump(a, b)
    inv = [m for m in drain(sam) if m["t"] == "invites"][-1]["invites"][0]
    b.hub.receive(sam, {"t": "accept_invite", "house": inv["house"], "invite": inv["invite"]})
    await pump(a, b)
    room = next(iter(a.hub.rooms.values()))
    assert room.seats == [ALEX, SAM_R] and room.mode == mode
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)
    return alex, sam, room


async def sam_asks(a, b, alex, sam, room, target_of) -> tuple[str, str]:
    """Play until it is Sam's turn, then Sam asks the player his page names
    as ``target_of(view, room_info)``. Returns (what the move named, the
    player the game recorded as asked)."""
    eng = room.session.engine
    for _ in range(40):
        if eng.finished:
            pytest.skip("the deal ended the game first")
        if eng.current.id == SAM_R:
            break
        target = room.seat_ids.get(SAM_R) if room.seat_ids else SAM_R
        alex_view = [m for m in drain(alex) if m["t"] == "view"]
        if alex_view:
            seats = {s["id"] for s in alex_view[-1]["view"]["seats"]} - {ALEX}
            target = seats.pop()
        a.hub.receive(alex, {"t": "act", "kind": "ask", "target": target, "rank": eng.current.hand[0].rank})
        await pump(a, b)
    assert eng.current.id == SAM_R
    msgs = drain(sam)
    view = [m for m in msgs if m["t"] == "view"][-1]["view"]
    info = [m for m in msgs if m["t"] == "room"]
    info = info[-1]["room"] if info else b.link._local_room(next(iter(b.link.guest.values())), SAM)
    named = target_of(view, info)
    before = len(eng.log)
    b.hub.receive(sam, {"t": "act", "kind": "ask", "target": named, "rank": eng.current.hand[0].rank})
    await pump(a, b)
    asked = [e for e in eng.log[before:] if e.get("player") == SAM_R and "target" in e]
    assert asked, "Sam's move never reached the game"
    assert not a.end.refused and not b.end.refused
    return named, asked[0]["target"]


def other_seat(view, info):
    """What a page does: the seat in its view that isn't its own player."""
    me = info.get("me")
    return next(s["id"] for s in view["seats"] if s["id"] != me)


@pytest.mark.parametrize("mode", ["live", "mail"])
async def test_a_new_host_with_an_old_guest(houses, mode):
    a, b = houses
    alex, sam, room = await gofish_table(a, b, mode)
    # The guest's own player keeps its id (an old guest finds it by "mine").
    room_mail = [m for m in b.end.received if m["t"] == "room"][-1]["info"]
    mine = [p for p in room_mail["players"] if p.get("mine")]
    assert [p["id"] for p in mine] == [SAM_R]
    alex_seat = room.seat_ids[ALEX]
    assert room_mail["host"] == alex_seat and ALEX not in repr(b.end.received)
    assert b.link._me(next(iter(b.link.guest.values())), SAM) == SAM_R
    # Its page names Alex by the seat id the views use; the host maps it back.
    named, asked = await sam_asks(a, b, alex, sam, room, other_seat)
    assert (named, asked) == (alex_seat, ALEX)
    if mode == "mail":
        assert not any(alex_seat in repr(e) for e in room.events)   # the log keeps profile ids


@pytest.mark.parametrize("mode", ["live", "mail"])
async def test_a_new_host_takes_a_profile_id_from_an_old_view(houses, mode):
    """A guest's view kept from before its host updated names Alex by his
    profile id: the move still reaches the game."""
    a, b = houses
    alex, sam, room = await gofish_table(a, b, mode)
    assert await sam_asks(a, b, alex, sam, room, lambda view, info: ALEX) == (ALEX, ALEX)


@pytest.mark.parametrize("mode", ["live", "mail"])
async def test_an_old_host_with_a_new_guest(houses, mode):
    a, b = houses
    old_host(a)
    alex, sam, room = await gofish_table(a, b, mode)
    room_mail = [m for m in b.end.received if m["t"] == "room"][-1]["info"]
    assert [p["id"] for p in room_mail["players"]] == [ALEX, SAM_R]     # 0.1.13's shape
    # The new page acts on 0.1.13's ids as they are.
    assert await sam_asks(a, b, alex, sam, room, other_seat) == (ALEX, ALEX)


@pytest.mark.parametrize("mode", ["live", "mail"])
async def test_a_view_to_a_guest_house_names_seats_as_its_room_info_does(houses, mode):
    """What an old guest page joins up: every id in a view the host sends
    is one its room info lists (so a player the page shows is one it can
    name in a move)."""
    a, b = houses
    _alex, _sam, room = await gofish_table(a, b, mode)
    info = [m for m in b.end.received if m["t"] == "room"][-1]["info"]
    ids = {p["id"] for p in info["players"]}
    view = [m for m in b.end.received if m["t"] == "view"][-1]["view"]
    assert {s["id"] for s in view["seats"]} <= ids
    assert view.get("turn") in ids
