"""Games 0.1.11 review fixes: the page never drops a picture its view shows;
a view the socket couldn't deliver doesn't count as having sent its
pictures; picture ids differ between server starts."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from domovoi import plugin_http
from domovoi.tests.auth_testkit import install_fake_db

from domovoi_plugin_games import core as gcore
from domovoi_plugin_games import hub as hubmod
from domovoi_plugin_games.hub import Hub

PIC = "data:image/png;base64," + "A" * hubmod.PIC_REF_MIN


class Clock:
    t = 1_700_000_000.0

    def __call__(self) -> float:
        return self.t


class Solo:
    """A one-player game whose view holds one big picture."""

    def __init__(self):
        self.finished, self.n = False, 0

    def apply(self, pid, payload):
        self.n += 1

    def view(self, pid):
        return {"n": self.n, "pic": PIC}


class SoloGame:
    id, name, plugin, min_players, max_players = "solo", "Solo", "tests", 1, 1

    def create(self, players, options, seed):
        return Solo()


def _page_js() -> str:
    src = (Path(__file__).parents[1] / "web" / "static" / "games.jsx").read_text(encoding="utf-8")
    return src[src.index("const PICS_KEEP"):src.index("function useHub(")]


def _node(script: str):
    out = subprocess.run(["node", "-e", _page_js() + script], capture_output=True, text=True,
                         timeout=30, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(shutil.which("node") is None, reason="node isn't installed")
def test_a_view_with_more_pictures_than_the_page_keeps_shows_them_all() -> None:
    got = _node("""
const cache = new Map(); const pics = {}; const view = [];
for (let i = 0; i < 200; i++) { pics['e-' + i] = 'data:image/png;base64,' + i; view.push({$pic: 'e-' + i}); }
const filled = fillPictures(cache, pics, view);
const again = fillPictures(cache, undefined, view);      // the same view shown again, nothing re-sent
process.stdout.write(JSON.stringify([filled, again].map((v) => v.filter((x) => x === '').length)));
""")
    assert got == [0, 0]


@pytest.mark.skipif(shutil.which("node") is None, reason="node isn't installed")
def test_new_pictures_never_push_out_the_ones_this_view_shows() -> None:
    got = _node("""
const cache = new Map();
for (let i = 0; i < 128; i++) cache.set('e-' + i, 'data:image/png;base64,' + i);
const pics = {}; for (let i = 200; i < 220; i++) pics['e-' + i] = 'data:image/png;base64,' + i;
const filled = fillPictures(cache, pics, {old: {$pic: 'e-0'}, fresh: {$pic: 'e-210'}});
const later = fillPictures(cache, undefined, {old: {$pic: 'e-0'}});
process.stdout.write(JSON.stringify([filled, later, cache.size]));
""")
    filled, later, size = got
    assert filled == {"old": "data:image/png;base64,0", "fresh": "data:image/png;base64,210"}
    assert later == {"old": "data:image/png;base64,0"}
    assert size == 128


def test_picture_ids_differ_between_server_starts() -> None:
    one = Hub(lambda: [])._pic_id(PIC)
    two = Hub(lambda: [])._pic_id(PIC)
    assert one != two and one.endswith("-1") and two.endswith("-1")


def test_a_view_the_socket_drops_as_too_big_doesnt_count_as_sent(monkeypatch) -> None:
    monkeypatch.setattr(gcore, "MAX_OUT_BYTES", hubmod.PIC_REF_MIN // 2)
    install_fake_db(monkeypatch, admin=True, sessions={"admin"}, device_token="household-token")
    for d in (plugin_http._mounted, plugin_http._plugin_enabled, plugin_http._open_sockets):
        d.pop("games", None)
    hub = Hub(lambda: [SoloGame()], clock=Clock(), wall=Clock(), rng=random.Random(1))
    app = FastAPI()
    plugin_http.mount_plugin_router(app, "games", gcore.build_router(hub))
    try:
        with TestClient(app).websocket_connect("/v1/plugins/games/live?token=household-token") as ws:
            ws.send_text('{"t":"hello","profile":{"id":"player-0001","name":"Alex"},"key":"key-of-player-0001"}')
            assert ws.receive_json()["t"] == "welcome"
            ws.send_text('{"t":"create","game":"solo"}')
            ws.send_text('{"t":"start"}')
            seen = []
            while not any(m.get("message") == "that was too big to show" for m in seen):
                seen.append(ws.receive_json())
            ws.send_text('{"t":"ping"}')
            while ws.receive_json()["t"] != "pong":
                pass
            (conn,) = hub.conns.values()
            assert not conn.sent_pics                    # the dropped view's picture isn't counted as there
    finally:
        for d in (plugin_http._mounted, plugin_http._plugin_enabled, plugin_http._open_sockets):
            d.pop("games", None)


def test_the_picture_ids_held_are_bounded_in_bytes(monkeypatch) -> None:
    monkeypatch.setattr(hubmod, "PIC_IDS_BYTES", 3 * len(PIC) + 10)
    h = Hub(lambda: [])
    for n in range(10):
        h._pic_id(PIC[:-4] + f"{n:04d}")                 # ten different pictures of the same size
    assert len(h._pic_ids) == 3 and h._pic_bytes == sum(len(u) for u in h._pic_ids)
    assert PIC[:-4] + "0009" in h._pic_ids               # the newest are the ones kept
