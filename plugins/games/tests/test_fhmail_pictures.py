"""R7-FHMAIL-1: a picture reference is filled in with a whole picture, so a
move or view may hold only a few, counted before anything is filled; each
picture's data URL is built once; the link's picture maps stay bounded."""

from __future__ import annotations

import random

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from domovoi import plugin_http
from domovoi.tests.auth_testkit import install_fake_db

from domovoi_plugin_games import core as gcore
from domovoi_plugin_games.hub import Hub, Room
from domovoi_plugin_games.link import pictures as pix
from domovoi_plugin_games.link.link import GuestTable, Link

HOUSE = "f" * 32
CODE = "BCDF"
GUEST = "p-sam-00001"


class Text:
    def __init__(self, text: str) -> None:
        self.text = text


class Image:
    """Stands in for core's FriendImage: its own PNG and its tag."""

    def __init__(self, n: int, code: str = CODE) -> None:
        self.png = b"\x89PNG" + n.to_bytes(4, "big") * 1000
        self.ref = f"{n:016x}"
        self.tag = Text(pix.tag_for(code, self.ref))


class Game:
    id, name, plugin, min_players, max_players = "sketch", "Sketch", "tests", 2, 8
    takes_pictures = True


class CardGame:
    """A game that takes no pictures (Cards' games): it ignores extra keys."""

    id, name, plugin, min_players, max_players = "spades", "Spades", "tests", 2, 4


class Clock:
    t = 1_700_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def host(monkeypatch):
    """A table hosted here with a friend house's player at it; the hub's
    remote_act records what reaches it, and png_data_url is counted."""
    h = Hub(lambda: [Game()], rng=random.Random(1))
    link = Link(h, transport=None, clock=Clock())
    h.attach_link(link)
    h.rooms[CODE] = Room(CODE, Game(), "p-alex-0001", ["p-alex-0001", f"{HOUSE}|{GUEST}"])
    acts: list = []
    monkeypatch.setattr(h, "remote_act", lambda rid, code, payload: acts.append(payload))
    sent: list = []
    monkeypatch.setattr(link, "send", lambda house, msg, **kw: sent.append(msg))
    built = {"n": 0}
    real = pix.png_data_url

    def counted(png: bytes) -> str:
        built["n"] += 1
        return real(png)
    monkeypatch.setattr(pix, "png_data_url", counted)
    return h, link, acts, sent, built


def act(link: Link, payload: dict) -> None:
    link._dispatch(HOUSE, {"t": "act", "room": CODE, "player": GUEST, "payload": payload})


@pytest.mark.parametrize("n", [pix.MAX_REFS + 1, 2700])
def test_a_move_with_too_many_picture_references_is_refused_unfilled(host, n) -> None:
    h, link, acts, sent, built = host
    image = Image(1)
    link._picture_arrived(HOUSE, image)
    assert built["n"] == 1                                   # made once, as it arrived
    act(link, {"strokes": [pix.PREFIX + image.ref] * n})
    assert acts == [] and built["n"] == 1                    # nothing filled in
    assert sent[-1]["t"] == "error" and "too many pictures" in sent[-1]["message"]
    assert not link.parked


def test_eight_references_still_work_and_reuse_the_built_picture(host) -> None:
    h, link, acts, sent, built = host
    images = [Image(n) for n in range(4)]
    for im in images:
        link._picture_arrived(HOUSE, im)
    refs = [pix.PREFIX + im.ref for im in images] * 2          # 8, with repeats
    act(link, {"strokes": refs})
    (payload,) = acts
    assert all(s.startswith("data:image/png;base64,") for s in payload["strokes"])
    assert payload["strokes"][0] is payload["strokes"][4]      # the same string, not a copy
    assert built["n"] == 4


def test_the_picture_maps_stay_within_the_table_limit(host) -> None:
    h, link, acts, sent, built = host
    for n in range(pix.PER_TABLE * 3):
        im = Image(n)
        link._picture_arrived(HOUSE, im)
        act(link, {"strokes": [pix.PREFIX + im.ref]})
    assert len(link.pic_in[(HOUSE, CODE)]) == pix.PER_TABLE
    assert len(link.pic_url) == pix.PER_TABLE
    assert len(link.pic_origin) <= pix.PER_TABLE
    h.rooms.pop(CODE)
    link._forget_pictures(CODE)
    assert not link.pic_url and not link.pic_origin


def _guest():
    h = Hub(lambda: [Game()], rng=random.Random(1))
    link = Link(h, transport=None, clock=Clock())
    h.attach_link(link)
    t = GuestTable(HOUSE, CODE, "live", {"p-alex-0001"})
    link.guest[(HOUSE, CODE)] = t
    return h, link, t


@pytest.mark.parametrize("n", [pix.MAX_REFS + 1, 2700])
def test_a_hosts_view_with_too_many_references_shows_gaps_unfilled(monkeypatch, n) -> None:
    h, link, t = _guest()
    im = Image(1)
    link._picture_arrived(HOUSE, im)
    calls = []
    monkeypatch.setattr(pix, "png_data_url", lambda png: calls.append(1) or "x")
    link._dispatch(HOUSE, {"t": "view", "room": CODE, "player": "p-alex-0001", "n": 1,
                           "view": {"cards": [pix.PREFIX + im.ref] * n}})
    assert "p-alex-0001" in t.views                      # kept: the game's state goes on
    assert link._view_for(t, "p-alex-0001") == {"cards": [""] * n} and not calls


def test_a_hosts_view_with_eight_references_is_filled(monkeypatch) -> None:
    h, link, t = _guest()
    im = Image(1)
    link._picture_arrived(HOUSE, im)
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex"}, "key": "key-of-p-alex-0001"})
    h.seat_of["p-alex-0001"] = link.focus_key(HOUSE, CODE)
    link._dispatch(HOUSE, {"t": "view", "room": CODE, "player": "p-alex-0001", "n": 1,
                           "view": {"cards": [pix.PREFIX + im.ref] * pix.MAX_REFS}})
    views = []
    while not conn.outbox.empty():
        m = conn.outbox.get_nowait()
        if m["t"] == "view":
            views.append(m["view"])
    assert views and all(s.startswith("data:image/png") for s in views[-1]["cards"])


def test_a_stored_view_over_the_limit_shows_gaps() -> None:
    h, link, t = _guest()
    im = Image(1)
    link._picture_arrived(HOUSE, im)
    t.views["p-alex-0001"] = {"cards": [pix.PREFIX + im.ref] * 50}      # saved before the check
    assert link._view_for(t, "p-alex-0001") == {"cards": [""] * 50}


def test_an_outgoing_message_too_big_for_the_page_becomes_an_error(monkeypatch) -> None:
    monkeypatch.setattr(gcore, "MAX_OUT_BYTES", 200)
    install_fake_db(monkeypatch, admin=True, sessions={"admin"}, device_token="household-token")
    for d in (plugin_http._mounted, plugin_http._plugin_enabled, plugin_http._open_sockets):
        d.pop("games", None)
    app = FastAPI()
    plugin_http.mount_plugin_router(app, "games", gcore.build_router(Hub(lambda: [Game()])))
    try:
        with TestClient(app).websocket_connect("/v1/plugins/games/live?token=household-token") as ws:
            ws.send_text('{"t":"hello","profile":{"id":"player-0001","name":"Alex"},"key":"key-of-player-0001"}')
            assert ws.receive_json() == {"t": "error", "message": "that was too big to show"}
            ws.send_text('{"t":"ping"}')
            assert ws.receive_json() == {"t": "pong"}
    finally:
        for d in (plugin_http._mounted, plugin_http._plugin_enabled, plugin_http._open_sockets):
            d.pop("games", None)


def test_a_mail_repeating_one_reference_thousands_of_times_is_quick_and_small(host) -> None:
    import time
    import tracemalloc

    h, link, acts, sent, built = host
    image = Image(1)
    link._picture_arrived(HOUSE, image)
    payload = {"strokes": [pix.PREFIX + image.ref] * 2700}
    tracemalloc.start()
    t0 = time.perf_counter()
    act(link, payload)
    took = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert acts == [] and took < 0.5 and peak < 1024 * 1024


def test_the_filled_bytes_of_one_move_are_capped(host, monkeypatch) -> None:
    h, link, acts, sent, built = host
    images = [Image(n) for n in range(3)]
    for im in images:
        link._picture_arrived(HOUSE, im)
    from domovoi_plugin_games import hub as hubmod

    one = len(link.pic_url[(HOUSE, CODE, images[0].ref)][0])
    monkeypatch.setattr(hubmod, "MESSAGE_MAX", one * 3 + 200)
    act(link, {"strokes": [pix.PREFIX + im.ref for im in images]})
    assert len(acts) == 1                                  # within a household message: fine
    act(link, {"strokes": [pix.PREFIX + im.ref for im in images] + [pix.PREFIX + images[0].ref]})
    assert len(acts) == 1 and "too big" in sent[-1]["message"]


def test_a_view_over_the_byte_cap_shows_gaps(monkeypatch) -> None:
    h, link, t = _guest()
    im = Image(1)
    link._picture_arrived(HOUSE, im)
    monkeypatch.setattr(pix, "MAX_FILLED_BYTES", 10)
    t.views["p-alex-0001"] = {"cards": [pix.PREFIX + im.ref] * 2}
    assert link._view_for(t, "p-alex-0001") == {"cards": ["", ""]}


def test_a_new_picture_under_a_held_reference_leaves_no_stale_origin(host) -> None:
    h, link, acts, sent, built = host
    for n in range(50):
        im = Image(n)
        im.ref = "00000000000000aa"                      # the friend reuses one reference
        im.tag = Text(pix.tag_for(CODE, im.ref))
        link._picture_arrived(HOUSE, im)
        act(link, {"strokes": [pix.PREFIX + im.ref]})
    assert len(acts) == 50
    assert len(link.pic_origin) == 1 and len(link.pic_url) == 1
    (origin,) = link.pic_origin.values()
    assert origin[2].png == Image(49).png                # the newest picture, not an old one


def test_the_caps_fit_core_pictures() -> None:
    from domovoi.plugins_runtime.isolated import IMAGE_OUT_MAX

    assert pix.CORE_PNG_MAX == IMAGE_OUT_MAX
    assert len(pix.png_data_url(b"\0" * IMAGE_OUT_MAX)) == pix.DATA_URL_MAX
    assert pix.MAX_FILLED_BYTES >= pix.DATA_URL_MAX     # one picture at core's largest always fits
    assert gcore.MAX_OUT_BYTES > pix.MAX_FILLED_BYTES + 64 * 1024


def test_a_game_that_takes_no_pictures_stores_none(host) -> None:
    h, link, acts, sent, built = host
    h.rooms[CODE].game = CardGame()
    im = Image(1)
    link._picture_arrived(HOUSE, im)
    act(link, {"card": "AS", "x": [pix.PREFIX + im.ref] * 8, "y": "data:image/png;base64,AAAA"})
    (payload,) = acts
    assert payload == {"card": "AS", "x": [""] * 8, "y": ""}
    assert not link.pic_origin and not link.parked


def test_a_friends_move_is_never_bigger_than_a_household_message(host) -> None:
    from domovoi_plugin_games import hub as hubmod

    h, link, acts, sent, built = host
    big = Image(1)
    big.png = bytes(hubmod.MESSAGE_MAX)                          # one picture past the limit
    link._picture_arrived(HOUSE, big)
    act(link, {"strokes": [pix.PREFIX + big.ref]})
    assert acts == [] and "too big" in sent[-1]["message"]
