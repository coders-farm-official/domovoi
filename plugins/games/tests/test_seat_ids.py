"""Seat ids (R7-KINFIELD-4): nobody is told another player's profile id.

The room info and every view name the other players by an opaque per-table
seat id; a player's own id stays as it is (reconnects, "your turn"); a
move that names a seat id reaches the game as the player id; a by-mail
table keeps its seat ids across a restart, and a row from before them
still loads. The two-house half is in test_online.py and
test_pictures_online.py.
"""

from __future__ import annotations

import json
import random

from domovoi_plugin_games.hub import SEAT_ID_RE, Hub

ALEX, SAM = "p-alex-0001", "p-sam-00001"


class Tag:
    """A toy game: a player tags another; the view keeps a score per player
    (keyed by id) and whose turn it is."""

    id = "tag"
    name = "Tag"
    plugin = "tests"
    min_players = 2
    max_players = 4
    online = True
    by_mail = True

    def create(self, players, options, seed):
        return TagSession([p["id"] for p in players])


class TagSession:
    def __init__(self, order):
        self.order = order
        self.score = {p: 0 for p in order}
        self.turn = 0
        self.finished = False
        self.tagged: list[str] = []

    def apply(self, pid, payload):
        target = payload.get("target")
        if target not in self.score or target == pid:
            raise ValueError("tag someone else at the table")
        self.tagged.append(target)
        self.score[pid] += 1
        self.turn = (self.turn + 1) % len(self.order)

    def awaiting(self):
        return self.order[self.turn]

    def view(self, pid):
        return {"turn": self.order[self.turn], "you": pid, "score": dict(self.score),
                "players": [{"id": p} for p in self.order], "tagged": list(self.tagged)}


class FakeStore:
    def __init__(self):
        self.tables: dict[str, dict] = {}

    def save_table(self, code, data):
        self.tables[code] = json.loads(json.dumps(data))

    def drop_table(self, code):
        self.tables.pop(code, None)


def make_hub(store=None):
    return Hub(lambda: [Tag()], rng=random.Random(3), store=store)


def hello(h, pid, name):
    c = h.connect()
    h.receive(c, {"t": "hello", "profile": {"id": pid, "name": name}, "key": f"key-of-{pid}"})
    return c


def drain(conn):
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out


def last(msgs, t):
    got = [m for m in msgs if m["t"] == t]
    assert got, f"no {t!r}"
    return got[-1]


def table(h, mode="live"):
    a, b = hello(h, ALEX, "Alex"), hello(h, SAM, "Sam")
    h.receive(a, {"t": "create", "game": "tag", "mode": mode})
    code = last(drain(a), "room")["room"]["code"]
    h.receive(b, {"t": "join", "code": code})
    h.receive(a, {"t": "start"})
    return a, b, h.rooms[code]


def test_others_are_seat_ids_and_your_own_id_stays() -> None:
    h = make_hub()
    a, b, room = table(h)
    sid_alex, sid_sam = room.seat_ids[ALEX], room.seat_ids[SAM]
    assert SEAT_ID_RE.match(sid_alex) and SEAT_ID_RE.match(sid_sam) and sid_alex != sid_sam
    sam_sees = drain(b)
    info = last(sam_sees, "room")["room"]
    assert [p["id"] for p in info["players"]] == [sid_alex, SAM]
    assert info["host"] == sid_alex
    view = last(sam_sees, "view")["view"]
    assert view["turn"] == sid_alex and view["you"] == SAM
    assert set(view["score"]) == {sid_alex, SAM}            # object keys too
    assert ALEX not in json.dumps(sam_sees)                  # never Alex's profile id, anywhere
    alex_sees = drain(a)
    assert last(alex_sees, "room")["room"]["host"] == ALEX
    assert SAM not in json.dumps(alex_sees)


def test_a_move_naming_a_seat_reaches_the_game_as_the_player() -> None:
    h = make_hub()
    a, b, room = table(h)
    drain(a), drain(b)
    h.receive(a, {"t": "act", "target": room.seat_ids[SAM]})
    assert room.session.tagged == [SAM]
    view = last(drain(b), "view")["view"]
    assert view["tagged"] == [SAM] and view["turn"] == SAM   # Sam's own id, as Sam is shown it
    h.receive(b, {"t": "act", "target": room.seat_ids[ALEX]})
    assert room.session.tagged == [SAM, ALEX]
    assert last(drain(a), "view")["view"]["tagged"] == [room.seat_ids[SAM], ALEX]


def test_a_reconnect_gets_the_same_seat_ids() -> None:
    h = make_hub()
    a, b, room = table(h)
    first = room.seat_ids[ALEX]
    h.disconnect(b)
    b2 = hello(h, SAM, "Sam")
    msgs = drain(b2)
    assert last(msgs, "welcome")["you"] == SAM
    assert last(msgs, "view")["view"]["turn"] == first
    assert [p["id"] for p in last(msgs, "room")["room"]["players"]] == [first, SAM]


def test_a_seat_id_shaped_profile_id_is_refused_so_the_page_makes_a_new_one() -> None:
    h = make_hub()
    c = h.connect()
    h.receive(c, {"t": "hello", "profile": {"id": "s-0123456789ab", "name": "Kim"}, "key": "k" * 20})
    err = last(drain(c), "error")
    assert err["code"] == "profile_taken"


def test_a_mail_table_keeps_its_seat_ids_and_its_stored_shape() -> None:
    store = FakeStore()
    h = make_hub(store)
    a, b, room = table(h, mode="mail")
    h.receive(a, {"t": "act", "target": room.seat_ids[SAM]})
    row = store.tables[room.code]
    # The stored seats and the log keep profile ids, as before.
    assert [s["id"] for s in row["seats"]] == [ALEX, SAM]
    assert set(row["seats"][0]) == {"id", "name", "color", "icon", "key"}
    assert row["events"] == [["act", ALEX, {"target": SAM}]]
    assert row["seat_ids"] == room.seat_ids

    fresh = make_hub(FakeStore())
    assert fresh.restore_table(room.code, row)
    again = fresh.rooms[room.code]
    assert again.seat_ids == room.seat_ids and again.session.tagged == [SAM]
    b2 = hello(fresh, SAM, "Sam")
    fresh.receive(b2, {"t": "open", "where": room.code})
    assert last(drain(b2), "view")["view"]["tagged"] == [SAM]


def test_a_row_from_before_seat_ids_still_loads() -> None:
    store = FakeStore()
    h = make_hub(store)
    _a, _b, room = table(h, mode="mail")
    row = dict(store.tables[room.code])
    row.pop("seat_ids")
    fresh = make_hub(FakeStore())
    assert fresh.restore_table(room.code, row)
    again = fresh.rooms[room.code]
    assert set(again.seat_ids) == {ALEX, SAM} and all(SEAT_ID_RE.match(v) for v in again.seat_ids.values())
    # The key binding came back with the seats, as before.
    c = fresh.connect()
    fresh.receive(c, {"t": "hello", "profile": {"id": SAM, "name": "Sam"}, "key": "someone-elses-key"})
    assert last(drain(c), "error")["code"] == "profile_taken"


def test_a_stored_seat_id_of_the_wrong_shape_is_replaced() -> None:
    store = FakeStore()
    h = make_hub(store)
    _a, _b, room = table(h, mode="mail")
    row = dict(store.tables[room.code], seat_ids={ALEX: SAM, SAM: "s-0123456789ab"})
    fresh = make_hub(FakeStore())
    assert fresh.restore_table(room.code, row)
    again = fresh.rooms[room.code]
    assert again.seat_ids[SAM] == "s-0123456789ab"
    assert again.seat_ids[ALEX] != SAM and SEAT_ID_RE.match(again.seat_ids[ALEX])
