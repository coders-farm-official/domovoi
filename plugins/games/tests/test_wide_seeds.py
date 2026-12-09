"""Deal seeds are 128 bits (R8-MAIN151-2): a 30-bit seed let a player try
every one against their own hand and read everyone else's. Fresh seeds come
from ``secrets``, a friend table's derived seed is never reduced, Euchre and
Spades still replay from a revealed seed (the fairness check), and a house
from before the change is told to update instead of getting a deal it can't
check."""

from __future__ import annotations

import hashlib
import secrets
import sys
from pathlib import Path

import pytest

from domovoi_plugin_games.hub import SEED_BITS, Hub
from domovoi_plugin_games.link import contract as c
from domovoi_plugin_games.link.link import derive_seed

sys.path.insert(0, str(Path(__file__).parent))
from test_online import HA, HB, drain, houses, last, pump, table  # noqa: E402,F401  (fixture)


def test_fresh_seeds_are_128_bits_from_secrets(monkeypatch) -> None:
    hub = Hub(lambda: [])                       # no test rng: the real path
    calls = []
    real = secrets.randbits
    monkeypatch.setattr(secrets, "randbits", lambda k: calls.append(k) or real(k))
    seeds = [hub._fresh_seed() for _ in range(200)]
    assert SEED_BITS == 128 and calls == [128] * 200
    assert all(0 <= s < 1 << 128 for s in seeds)
    assert max(s.bit_length() for s in seeds) > 120 and len(set(seeds)) == 200


def test_a_derived_seed_is_the_whole_128_bits_and_does_not_collide() -> None:
    seen = set()
    widths = []
    for _ in range(10_000):
        host, guest = secrets.token_bytes(32), [secrets.token_bytes(32)]
        s = derive_seed(host, guest)
        want = int.from_bytes(hashlib.sha256(host + b"".join(guest)).digest()[:16], "big")
        assert s == want                         # not reduced by any modulus
        seen.add(s)
        widths.append(s.bit_length())
    assert len(seen) == 10_000 and max(widths) > 120 and max(widths) <= 128


@pytest.mark.parametrize("game", ["spades", "euchre"])
async def test_a_wide_seed_deal_still_checks_out(houses, game) -> None:
    a, b = houses
    alex, sam = await table(a, b, game=game)
    a.hub.receive(alex, {"t": "start"})
    await pump(a, b)                                     # commit → reveal → deal
    room = next(iter(a.hub.rooms.values()))
    assert room.session is not None and room.seed.bit_length() > 64
    assert room.seed == derive_seed(room.deal["secret"], room.deal["secrets"])
    drain(sam)
    a.link.reveal_deal(room)                             # as at the game's end
    await pump(a, b)
    check = last(sam, "deal_check")
    assert check["ok"] is True and "fairly" in check["message"]


async def test_a_house_from_before_wide_seeds_is_told_to_update(houses) -> None:
    a, b = houses
    assert c.PROTO == 2 and c.V == 1                     # the envelope stays readable
    # An older house's hello (proto 1) still validates here...
    b.end.queue.append({"key": None, "id": "old-hello", "payload": c.encode(
        {"v": 1, "t": "hello", "proto": [1], "games": {"countdown": 1, "spades": 2}})})
    await pump(a, b)
    assert a.link.peers[HB]["proto"] == [1]
    # ...and names the mismatch instead of dealing a game it can't check.
    why = a.link.can_play(HB, "spades")
    assert why is not None and "different version" in why and "update" in why
    alex = a.player("p-alex-0001", "Alex")
    a.hub.receive(alex, {"t": "create", "game": "spades"})
    a.hub.receive(alex, {"t": "invite", "house": HB})
    msg = last(alex, "error")["message"]
    assert "different version" in msg and "update" in msg


async def test_a_by_mail_tables_wide_seed_is_saved_as_text() -> None:
    class Store:
        def __init__(self):
            self.tables = {}

        def save_table(self, code, data):
            self.tables[code] = data

    from domovoi_plugin_cards.games import CardGames

    store = Store()
    h = Hub(lambda: CardGames().game_types(), store=store)
    conn = h.connect()
    h.receive(conn, {"t": "hello", "profile": {"id": "p-alex-0001", "name": "Alex", "color": "#3d7fd9"}})
    h.receive(conn, {"t": "create", "game": "spades", "mode": "mail"})
    h.receive(conn, {"t": "start"})
    code, saved = next(iter(store.tables.items()))
    seed = h.rooms[code].seed
    assert saved["seed"] == str(seed) and seed.bit_length() > 64
    h2 = Hub(lambda: CardGames().game_types())
    assert h2.restore_table(code, saved) and h2.rooms[code].seed == seed
