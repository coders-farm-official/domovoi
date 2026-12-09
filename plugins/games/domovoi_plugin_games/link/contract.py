"""The Play Online JSON contract, version 1. This module is where the
contract lives: :data:`SCHEMA` is the whole of it.

Every mail between two houses' games hubs is one JSON object with ``v``
(contract version) and ``t`` (type). It travels as Friend Houses plugin
mail (SDK 1.19): at most 16 KiB on the wire (``encode``), decoded in
core's container (``domovoi_isolated_games.decode``) and checked by core
against :data:`SCHEMA` before the hub sees it. Every string then arrives
as a ``FriendText``; :func:`plain` turns the value back into plain data
for the hub, which only ever shows it as text.

What is pinned exactly here is the hub's own envelope. Game moves
(``act.payload``) and views (``view.view``) are bounded JSON
(:func:`json_any`): the game engines re-check every move, and views are
only shown.
"""

from __future__ import annotations

import json
import zlib
from typing import Any

V = 1                              # the envelope's version: every message carries it
# What a house's hello says it plays (link.can_play compares it). Kept apart
# from V so an older house still reads our hello and both sides name the
# mismatch ("one of you needs to update") instead of waiting on a hello
# that never validates. 2: deal seeds are 128 bits (R8-MAIN151-2), so an
# older guest would replay a revealed deal from the wrong seed.
PROTO = 2
PAYLOAD_MAX = 16 * 1024            # Friend Houses plugin mail
ID = {"type": "string", "minLength": 1, "maxLength": 64}
# A player as a table's host names it: a local id, or "<house_id>|<id>"
# for a player from a friend house (house ids are 32 hex).
RID = {"type": "string", "minLength": 1, "maxLength": 100}
CODE = {"type": "string", "minLength": 4, "maxLength": 8}
NAME = {"type": "string", "maxLength": 40}
COLOR = {"type": "string", "maxLength": 7}
INVITE = {"type": "string", "minLength": 8, "maxLength": 32}
COUNTER = {"type": "integer", "minimum": 0, "maximum": 2 ** 53 - 1}
MODE = {"enum": ["live", "mail"]}       # played now, or by mail over days
HEX32 = {"type": "string", "minLength": 64, "maxLength": 64}     # 32 bytes, hex


def json_any(depth: int) -> dict:
    """Any JSON value nested at most ``depth`` deep (core's schema has no
    ``$ref``, so the nesting is spelled out)."""
    leaves = [{"type": "string"}, {"type": "number"}, {"type": "boolean"}, {"type": "null"}]
    if depth <= 0:
        return {"anyOf": leaves}
    inner = json_any(depth - 1)
    return {"anyOf": leaves + [
        {"type": "array", "items": inner, "maxItems": 200},
        {"type": "object", "additionalProperties": inner},
    ]}


def _msg(t: str, props: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {"v": {"enum": [V]}, "t": {"enum": [t]}, **props},
        "required": ["v", "t", *required],
    }


PLAYER = {"type": "object", "properties": {"id": ID, "name": NAME, "color": COLOR},
          "required": ["id", "name"]}
ROOM_PLAYER = {"type": "object", "properties": {
    "id": RID, "name": NAME, "color": COLOR, "connected": {"type": "boolean"},
    "mine": {"type": "boolean"}}, "required": ["id", "name"]}
GAME = {"type": "object", "properties": {
    "id": ID, "name": NAME, "plugin": ID, "min_players": COUNTER, "max_players": COUNTER,
    "description": {"type": "string", "maxLength": 200}, "options": json_any(3),
    "online": {"type": "boolean"}},
    "required": ["id", "name", "plugin", "min_players", "max_players"]}

MESSAGES = {
    "hello": _msg("hello", {
        "proto": {"type": "array", "items": COUNTER, "maxItems": 8},
        "games": {"type": "object", "additionalProperties": COUNTER},
    }, ["proto", "games"]),
    "invite": _msg("invite", {
        "invite": INVITE, "room": CODE, "game": ID, "game_v": COUNTER,
        "game_name": NAME, "host_name": NAME, "seats": COUNTER, "expires": COUNTER, "mode": MODE,
    }, ["invite", "room", "game", "game_v", "host_name", "seats", "expires"]),
    "invite_cancel": _msg("invite_cancel", {"invite": INVITE}, ["invite"]),
    "join": _msg("join", {"invite": INVITE, "player": PLAYER}, ["invite", "player"]),
    "decline": _msg("decline", {"invite": INVITE}, ["invite"]),
    "leave": _msg("leave", {"room": CODE, "player": ID}, ["room", "player"]),
    "room": _msg("room", {"room": CODE, "n": COUNTER, "info": {"type": "object", "properties": {
        "game": GAME, "host": RID, "state": {"enum": ["lobby", "playing", "finished"]},
        "options": json_any(3), "mode": MODE,
        "players": {"type": "array", "items": ROOM_PLAYER, "maxItems": 16},
    }, "required": ["game", "host", "state", "players"]}}, ["room", "n", "info"]),
    "act": _msg("act", {"room": CODE, "player": ID, "payload": json_any(4)},
                ["room", "player", "payload"]),
    "view": _msg("view", {"room": CODE, "player": ID, "n": COUNTER, "view": json_any(6)},
                 ["room", "player", "n", "view"]),
    "error": _msg("error", {"room": CODE, "player": ID, "message": {"type": "string", "maxLength": 200}},
                  ["room", "player", "message"]),
    "resync": _msg("resync", {"room": CODE}, ["room"]),
    # A fair deal: the host commits to a secret (its hash) before the
    # deal, each guest house answers with a secret of its own, the seed is
    # derived from all of them, and the host reveals its secret only when
    # the game is over (a seed known during play would show every hand).
    "seed_commit": _msg("seed_commit", {"room": CODE, "hash": HEX32}, ["room", "hash"]),
    "seed_reveal": _msg("seed_reveal", {"room": CODE, "secret": HEX32}, ["room", "secret"]),
    "deal_proof": _msg("deal_proof", {"room": CODE, "secret": HEX32,
                                      "secrets": {"type": "array", "items": HEX32, "maxItems": 8}},
                       ["room", "secret", "secrets"]),
    "bye": _msg("bye", {"room": CODE, "reason": {"type": "string", "maxLength": 40}}, ["room"]),
}

#: Registered with ``sdk.friend_houses.on_mail``: core checks every
#: decoded mail against it.
SCHEMA = {"anyOf": list(MESSAGES.values())}


class TooLarge(ValueError):
    """A message that doesn't fit one mail."""


def encode(msg: dict) -> bytes:
    """One mail's bytes: compressed when that's smaller."""
    if msg.get("v") != V or msg.get("t") not in MESSAGES:
        raise ValueError("not a contract message")
    raw = json.dumps(msg, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    z = zlib.compress(raw, 9)
    out = b"z" + z if len(z) < len(raw) else b"j" + raw
    if len(out) > PAYLOAD_MAX:
        raise TooLarge(f"{msg['t']} is {len(out)} bytes; a mail holds {PAYLOAD_MAX}")
    return out


def plain(value: Any) -> Any:
    """A decoded mail's value with every ``FriendText`` turned back into
    its text (for the hub's state and the page, which shows it as text)."""
    text = getattr(value, "text", None)
    if isinstance(text, str) and not isinstance(value, (str, dict, list)):
        return text
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    return value
