"""Games 0.1.11: a game that finishes on its own still sends its final views;
pictures go to a page once and then by reference; one hello per connection."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi_plugin_games import hub as hubmod
from domovoi_plugin_games.hub import Hub


class Clock:
    t = 1_700_000_000.0

    def __call__(self) -> float:
        return self.t


PIC_A = "data:image/png;base64," + "A" * hubmod.PIC_REF_MIN
PIC_B = "data:image/png;base64," + "B" * hubmod.PIC_REF_MIN


class Session:
    """Two pictures in every view, a counter, and a thread that can finish it."""

    def __init__(self, order):
        self.order, self.n, self.finished, self.tick_hz = order, 0, False, 30

    def apply(self, pid, payload):
        self.n += 1

    def view(self, pid):
        return {"n": self.n, "me": pid, "left": PIC_A, "right": [PIC_B], "small": "data:image/png;base64,QQ==",
                "over": self.finished}

    def tick(self, now):
        return False                                   # the game's own thread moves it, not the hub


class Game:
    id, name, plugin, min_players, max_players = "pics", "Pics", "tests", 2, 4

    def create(self, players, options, seed):
        return Session([p["id"] for p in players])


def drain(conn):
    out = []
    while not conn.outbox.empty():
        out.append(conn.outbox.get_nowait())
    return out


def hello(h, n):
    c = h.connect()
    h.receive(c, {"t": "hello", "profile": {"id": f"player-{n:04d}", "name": f"P{n}"}, "key": f"key-of-player-{n:04d}"})
    return c


@pytest.fixture
def table():
    h = Hub(lambda: [Game()], clock=Clock(), wall=Clock(), rng=random.Random(1))
    a, b = hello(h, 1), hello(h, 2)
    h.receive(a, {"t": "create", "game": "pics"})
    code = next(iter(h.rooms))
    h.receive(b, {"t": "join", "code": code})
    h.receive(a, {"t": "start"})
    return h, a, b, h.rooms[code]


def views(conn):
    return [m for m in drain(conn) if m["t"] == "view"]


def test_a_game_finished_by_its_own_thread_sends_its_final_views_once(table) -> None:
    h, a, b, room = table
    drain(a), drain(b)
    room.session.finished = True                       # the game's thread ended it between ticks
    h.tick()
    (va,) = views(a)
    (vb,) = views(b)
    assert va["view"]["over"] is True and vb["view"]["over"] is True
    h.tick()
    assert views(a) == [] and views(b) == []           # once, not on every tick


def test_pictures_go_to_a_page_once_then_by_reference(table) -> None:
    h, a, b, room = table
    first = views(a)[-1]                               # the start pushed the views
    ids = set(first.get("pics", {}))
    assert len(ids) == 2 and set(first["pics"].values()) == {PIC_A, PIC_B}
    assert first["view"]["left"] == {"$pic": next(k for k, v in first["pics"].items() if v == PIC_A)}
    assert first["view"]["small"] == "data:image/png;base64,QQ=="        # small strings stay as they are
    h.receive(a, {"t": "act"})
    (again,) = views(a)
    assert "pics" not in again                          # nothing re-sent
    assert again["view"]["left"] == first["view"]["left"] and again["view"]["right"] == first["view"]["right"]
    # a new connection of that player gets the pictures again
    a2 = h.connect()
    h.receive(a2, {"t": "hello", "profile": {"id": "player-0001", "name": "P1"}, "key": "key-of-player-0001"})
    v2 = [m for m in drain(a2) if m["t"] == "view"][-1]
    assert set(v2["pics"].values()) == {PIC_A, PIC_B}


def test_a_page_that_may_have_dropped_a_picture_is_sent_it_again(monkeypatch) -> None:
    monkeypatch.setattr(hubmod, "CONN_PICS_MAX", 1)      # the page is assumed to keep one picture
    h = Hub(lambda: [Game()], clock=Clock(), wall=Clock(), rng=random.Random(1))
    a, b = hello(h, 1), hello(h, 2)
    h.receive(a, {"t": "create", "game": "pics"})
    h.receive(b, {"t": "join", "code": next(iter(h.rooms))})
    h.receive(a, {"t": "start"})
    drain(a)
    h.receive(a, {"t": "act"})                           # two pictures, room for one: one is sent again
    (v,) = views(a)
    assert v.get("pics")


def test_a_second_hello_on_one_connection_is_refused_and_sends_no_views(table) -> None:
    h, a, b, room = table
    drain(a)
    h.receive(a, {"t": "hello", "profile": {"id": "player-0001", "name": "P1"}, "key": "key-of-player-0001"})
    out = drain(a)
    assert [m["t"] for m in out] == ["error"] and "already said hello" in out[0]["message"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node isn't installed")
def test_the_page_fills_picture_references_back_in() -> None:
    src = (Path(__file__).parents[1] / "web" / "static" / "games.jsx").read_text(encoding="utf-8")
    start, end = src.index("const PICS_KEEP"), src.index("function useHub(")
    script = src[start:end] + """
const cache = new Map();
const one = fillPictures(cache, {p1: 'data:image/png;base64,AAAA'}, {a: {$pic: 'p1'}, b: [{$pic: 'p1'}], c: 'x', d: {$pic: 'p9'}});
const two = fillPictures(cache, undefined, {a: {$pic: 'p1'}, e: {$pic: 'p1', other: 1}});
process.stdout.write(JSON.stringify([one, two]));
"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    one, two = json.loads(out)
    assert one == {"a": "data:image/png;base64,AAAA", "b": ["data:image/png;base64,AAAA"], "c": "x", "d": ""}
    assert two == {"a": "data:image/png;base64,AAAA", "e": {"$pic": "p1", "other": 1}}
